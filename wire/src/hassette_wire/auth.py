from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MIN_PASSWORD_LENGTH = 8
"""The fewest characters a new password may have. There are no other rules about what it contains."""

MAX_PASSWORD_LENGTH = 1024
"""The most characters a password may have, so hashing one is never expensive."""

MAX_USERNAME_LENGTH = 100
MAX_TOKEN_NAME_LENGTH = 100
MAX_SETUP_CODE_LENGTH = 200

Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_USERNAME_LENGTH)]
"""The account's username, with surrounding spaces removed. Matched exactly, upper and lower case included."""

Password = Annotated[str, Field(max_length=MAX_PASSWORD_LENGTH)]
"""A password someone already has, so it isn't held to ``MIN_PASSWORD_LENGTH``."""

NewPassword = Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)]

TokenName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TOKEN_NAME_LENGTH)]


class AuthStatusResponse(BaseModel):
    """Response for ``GET /api/auth/status``, which needs no credential: which page a signed-out browser shows.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    account_exists: bool
    """Whether the server has its account, so the page is sign-in rather than setup."""

    setup_code_required: bool
    """Whether creating the account needs the code from the startup log. False once the account exists, through a
    trusted proxy, and while sign-in is turned off."""


class SetupRequest(BaseModel):
    """Request body for ``POST /api/auth/setup``: creates the server's one account.

    Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    username: Username
    password: NewPassword
    setup_code: str | None = Field(default=None, max_length=MAX_SETUP_CODE_LENGTH)
    """The code printed in the startup log. Needed only when ``GET /api/auth/status`` says so."""


class SessionRequest(BaseModel):
    """Request body for ``POST /api/auth/session``: signs a browser in.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    username: Username
    password: Password


class AccountResponse(BaseModel):
    """Response for ``GET /api/auth/account``: the account, and how this caller reaches it.

    Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    username: str | None
    """The account's username, or null when the server has no account yet."""

    signed_in: bool
    """Whether this caller is signed in with a session, so there is something to sign out of."""

    current_password_required: bool
    """Whether changing the password asks for the current one. False through a trusted proxy, and while
    sign-in is turned off."""


class PasswordChangeRequest(BaseModel):
    """Request body for ``PUT /api/auth/account/password``.

    Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    new_password: NewPassword
    current_password: Password | None = None
    """Needed from a signed-in browser, and ignored from a trusted proxy."""


class ApiTokenInfo(BaseModel):
    """One API token as the token list shows it. The token itself is shown only when it's created.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    id: int
    name: str
    created_at: float
    """When it was created, in Unix seconds."""

    last_used_at: float | None
    """When it was last used, to within an hour, in Unix seconds. Null when it never was."""

    replaceable: bool
    """Whether this is the token the add-on pairs with Home Assistant with. It can be replaced but not revoked."""


class CreateTokenRequest(BaseModel):
    """Request body for ``POST /api/auth/tokens``.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    name: TokenName


class CreatedTokenResponse(BaseModel):
    """Response for ``POST /api/auth/tokens``.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    token: str
    """The token. The server keeps only its hash, so this is the one time it's shown."""

    info: ApiTokenInfo


class AuthActionResponse(BaseModel):
    """Response for an auth request that has nothing to return beyond having worked.

    Exists only for the web UI and `hassette login`, and may change with them.
    """

    status: Literal["ok"] = "ok"
