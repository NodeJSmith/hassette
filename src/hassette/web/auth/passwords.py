"""Password hashing and the limit on wrong guesses."""

import asyncio
import secrets
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from hassette_wire import ProblemCode
from limits import RateLimitItemPerMinute
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter

from hassette.utils.async_utils import finish_even_if_cancelled
from hassette.web.errors import WebApiError

WRONG_PASSWORD_LIMIT = RateLimitItemPerMinute(10, 5)
"""Wrong passwords allowed in one window, which starts at the first of them: 10 in 5 minutes."""


class PasswordGate:
    """Hashes and checks passwords one at a time, and stops checking after too many wrong ones.

    The limit covers the whole server, because behind a proxy every caller can share one address. It lives in memory,
    for the life of the process.
    """

    def __init__(self) -> None:
        self.hasher = PasswordHasher()
        self.limiter = FixedWindowRateLimiter(MemoryStorage())
        self.lock = asyncio.Lock()
        """Held from the limit check until a wrong guess is counted, so guesses sent together can't all pass the check
        first. It also keeps to one hash at a time, since each uses 64 MiB."""
        self.decoy_hash: str | None = None

    async def check(self, password: str, password_hash: str | None) -> bool:
        """Whether ``password`` matches, counting it as a wrong guess when it doesn't.

        Args:
            password: What the caller typed.
            password_hash: The hash to match, or ``None`` when the username is already known to be wrong. That takes as
                long as a real check and counts the same, so the answer doesn't say which of the two was wrong.

        Raises:
            WebApiError: ``sign_in_paused``, without checking, when there were too many wrong guesses.
        """

        async def run() -> bool:
            async with self.lock:
                if not self.limiter.test(WRONG_PASSWORD_LIMIT):
                    raise self.paused_error()
                matches = await asyncio.to_thread(self.matches, password, password_hash)
                if not matches:
                    self.limiter.hit(WRONG_PASSWORD_LIMIT)
                return matches

        # A caller that hangs up mid-check must not get its guess for free.
        return await finish_even_if_cancelled(run())

    async def hash(self, password: str) -> str:
        """Hash a new password."""

        async def run() -> str:
            async with self.lock:
                return await asyncio.to_thread(self.hasher.hash, password)

        # A cancelled caller can't stop the thread, so the lock has to be held until it ends.
        return await finish_even_if_cancelled(run())

    def clear_wrong_guesses(self) -> None:
        """Forget every wrong guess, which ends a pause."""
        self.limiter.clear(WRONG_PASSWORD_LIMIT)

    def paused_error(self) -> WebApiError:
        """The error for a check refused by the limit, saying when to try again."""
        reset_at = self.limiter.get_window_stats(WRONG_PASSWORD_LIMIT).reset_time
        wait_seconds = max(1, round(reset_at - time.time()))
        minutes = -(-wait_seconds // 60)
        return WebApiError(
            ProblemCode.SIGN_IN_PAUSED,
            f"Too many wrong passwords. Try again in {minutes} minute{'' if minutes == 1 else 's'}.",
            headers={"Retry-After": str(wait_seconds)},
        )

    def matches(self, password: str, password_hash: str | None) -> bool:
        """Check a password against a hash, or against a throwaway one for ``None``. Runs in a worker thread."""
        if self.decoy_hash is None:
            self.decoy_hash = self.hasher.hash(secrets.token_urlsafe())
        try:
            self.hasher.verify(self.decoy_hash if password_hash is None else password_hash, password)
        except (VerificationError, InvalidHashError):
            return False
        return password_hash is not None
