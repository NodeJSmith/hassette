"""Error and exit rendering for :class:`hassette.cli.client.HassetteCLIClient`.

Human mode prints Rich-formatted errors to stderr; JSON mode writes one JSON error document to
stdout. Every handler exits the process: code 1 for an HTTP error, a malformed response, or a
usage error, and code 2 when the server could not be reached at all.
"""

import json
import sys
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, NoReturn

import httpx2 as httpx
from hassette_wire import ProblemCode
from rich.markup import escape

import hassette.cli.output as cli_output
from hassette.cli.target import CLI_AUTH_TOKEN_ENV, credential_source_names

EXIT_FAILURE = 1
"""Exit code for an HTTP error, a malformed response, or a usage error."""

EXIT_NETWORK_ERROR = 2
"""Exit code when the server could not be reached at all."""

CLI_AUTH_DOCS_URL = "https://hassette.readthedocs.io/en/stable/pages/cli/configuration/#signing-in"
"""Where an operator hitting a 401 goes next. Signing in to Hassette is separate from the Home Assistant
long-lived token, and nothing in a 401 hints at that unless the message says so."""

CLI_AUTH_REMEDIES = f"run `hassette login`, or set {CLI_AUTH_TOKEN_ENV} to an API token from the web UI's Account page"
"""How to give the CLI a credential that the target accepts."""


@dataclass(frozen=True)
class ErrorContext:
    """Everything the error renderers need to know about one CLI invocation's target.

    Attributes:
        json_mode: Write errors as a JSON document on stdout instead of Rich text on stderr.
        debug_mode: Include the request URL, method, and response body in error output.
        display_url: The target URL as shown to the operator.
        is_loopback: The target is on this machine; suppresses the ``Target:`` line and selects
            the 401 wording.
        insecure_source: What turned TLS verification off, when it wasn't an explicit flag on this
            invocation — a silent, durable opt-out worth warning about. ``None`` otherwise.
        credential_source_label: Where the attached credential came from, or ``None`` when no
            credential was attached.
    """

    json_mode: bool
    debug_mode: bool
    display_url: str
    is_loopback: bool
    insecure_source: str | None
    credential_source_label: str | None

    def print_tls_warning(self) -> None:
        """Print the "TLS verification is disabled" warning for the current ``display_url``."""
        cli_output.stderr_console.print(
            f"[bold yellow]Warning:[/bold yellow] TLS verification is disabled for {self.display_url} "
            f"({self.insecure_source}).",
            highlight=False,
        )

    def auth_failure_hint(self) -> str:
        """Explain a 401 in terms of the credential this invocation actually sent.

        A 401 with no context leaves two different failures looking identical: no credential
        was attached, or one was attached but belongs to a *different* instance. Naming the
        resolved source separates them.

        Two branches, in the order they are tested:

        - a credential resolved: names the source and says it was rejected
        - none resolved: lists the chain that came up empty; a remote target also gets the
          remote-side ``trusted_proxies`` remedy

        Returns:
            The parenthetical appended to the server's own 401 detail.
        """
        if self.credential_source_label is not None:
            # Deliberately not split by loopback/remote the way the no-credential cases are: the
            # remedy is the same either way. The proxy clause is remote-only on noise grounds,
            # not because loopback rules a proxy out — a local forward-auth gateway on a
            # loopback port is possible, but it is rare next to the dominant local case (a
            # revoked or wrong instance token), and the sentence above stays true either way
            # since it never claims Hassette itself was the rejecter.
            # Joined rather than concatenated so the spacing between clauses is visible in the
            # source: with += the correct output depends on every fragment carrying a trailing
            # space, which nothing in the code signals and a formatter could silently strip.
            sentences = [
                f"the credential sent came from {self.credential_source_label}, and it was rejected.",
                f"It may have been revoked, or belong to another server. To fix it, {CLI_AUTH_REMEDIES}.",
            ]
            if not self.is_loopback:
                sentences.append(
                    "If this target sits behind a forward-auth proxy, the proxy may be rejecting "
                    "the request before it reaches Hassette."
                )
            sentences.append(f"See {CLI_AUTH_DOCS_URL}")
            return " ".join(sentences)
        # Nothing resolved — distinguish this from "token was wrong" so the operator isn't left
        # guessing why an unauthenticated request failed.
        sentences = [
            f"no credential was sent: none of the CLI's credential sources ({credential_source_names()}) has one for "
            "this server.",
            f"To sign in, {CLI_AUTH_REMEDIES}.",
        ]
        if not self.is_loopback:
            sentences.append(
                "If this target sits behind a forward-auth proxy, configuring trusted_proxies on the "
                "remote instance also works, which requires access to that host and a restart."
            )
        sentences.append(f"See {CLI_AUTH_DOCS_URL}")
        return " ".join(sentences)

    def handle_http_error(self, response: httpx.Response) -> NoReturn:
        """Print HTTP error and exit with code 1."""
        outcomes = None
        code = None
        try:
            problem = response.json()
            detail = problem.get("detail") or response.text
            # An app action's problem body names what it did to each instance; --json passes that through.
            outcomes = problem.get("outcomes")
            code = problem.get("code")
        except (ValueError, AttributeError):
            detail = response.text

        # A wrong password at `hassette login` is a 401 too, but says so itself.
        if response.status_code == HTTPStatus.UNAUTHORIZED and code != ProblemCode.INVALID_CREDENTIALS:
            detail = f"{detail} ({self.auth_failure_hint()})"
        elif 300 <= response.status_code < 400:
            detail = (
                f"{detail} (this response is a redirect — likely a forward-auth login page in "
                "front of the target, not Hassette itself. See the reverse-proxy section of the "
                "CLI configuration docs.)"
            )

        # escape(): detail carries a server-supplied body and, for a 401, the resolved
        # credential source — which can be a filesystem path. Rich parses square brackets as
        # markup, so an unescaped "[/bold]" in either one raises MarkupError instead of
        # printing the error the operator needs.
        self.render_response_error(
            response,
            str(detail),
            heading=f"[bold red]Error {response.status_code}:[/bold red] {escape(str(detail))}",
            body=response.text,
            heading_highlight=None,
            outcomes=outcomes if isinstance(outcomes, list) else None,
        )

    def handle_malformed_response(self, response: httpx.Response, exc: Exception) -> NoReturn:
        """Print a clean error for a successful-status response whose body isn't usable.

        Reached when the HTTP status looked successful (2xx, or a tolerated 503) but the body
        is not valid JSON or doesn't match the expected model. Both point at the same root
        cause: the CLI isn't actually talking to a compatible hassette instance — wrong
        ``--server-url`` (a reverse proxy or unrelated service answering with a 200 HTML page)
        or CLI/server version skew. Exits like any other error path instead of letting the
        parse exception surface as a raw traceback.
        """
        if isinstance(exc, json.JSONDecodeError):
            reason = "the response body is not valid JSON"
        elif isinstance(exc, UnicodeDecodeError):
            reason = "the response body is not valid UTF-8"
        else:
            reason = f"the response body does not match the expected shape ({exc})"
        detail = (
            f"response from {response.url} is not a valid hassette API response — {reason}. "
            "Check --server-url and for CLI/server version skew."
        )

        # response.text re-triggers the same decode failure for a UnicodeDecodeError body, so the
        # debug body dump must not rely on it — decode leniently instead.
        # escape(): detail quotes the validation failure, which echoes the offending body value,
        # and the debug dump prints the body verbatim. Rich parses square brackets as markup, so
        # an unescaped closing tag in either raises MarkupError instead of printing the error.
        self.render_response_error(
            response,
            detail,
            heading=f"[bold red]Error:[/bold red] {escape(detail)}",
            body=response.content.decode("utf-8", errors="replace"),
            heading_highlight=False,
        )

    def render_response_error(
        self,
        response: httpx.Response,
        detail: str,
        *,
        heading: str,
        body: str,
        heading_highlight: bool | None,
        outcomes: list[Any] | None = None,
    ) -> NoReturn:
        """Render an error about a received response in the active output mode and exit with code 1.

        Shared by :meth:`handle_http_error` and :meth:`handle_malformed_response`, which differ only
        in the detail text, the human-mode heading, and how the debug body is decoded.
        ``heading_highlight`` is passed to Rich as-is: ``None`` defers to the console's setting.
        ``outcomes`` (an app action's per-instance outcomes) is added to the JSON document only.
        """
        target, tls_verified = self.target_and_tls()
        if self.json_mode:
            extra = (
                {"url": str(response.url), "method": response.request.method, "body": body} if self.debug_mode else None
            )
            _write_json_error(
                response.status_code,
                detail,
                debug_extra=extra,
                target=target,
                tls_verified=tls_verified,
                outcomes=outcomes,
            )
        else:
            cli_output.stderr_console.print(heading, highlight=heading_highlight)
            if target is not None:
                cli_output.stderr_console.print(f"[dim]Target:[/dim] {target}", highlight=False)
            if tls_verified is False:
                self.print_tls_warning()
            if self.debug_mode:
                cli_output.stderr_console.print(f"  [dim]URL:[/dim]    {response.request.method} {response.url}")
                cli_output.stderr_console.print(f"  [dim]Body:[/dim]   {escape(body)}")
        sys.exit(EXIT_FAILURE)

    def handle_network_error(self, message: str) -> NoReturn:
        """Print a network error and exit with code 2."""
        target, tls_verified = self.target_and_tls()
        if self.json_mode:
            _write_json_error(None, message, target=target, tls_verified=tls_verified)
        else:
            cli_output.stderr_console.print(f"[bold red]Network error:[/bold red] {message}")
            if tls_verified is False:
                self.print_tls_warning()
        sys.exit(EXIT_NETWORK_ERROR)

    def target_and_tls(self) -> tuple[str | None, bool | None]:
        """Derive the JSON-error envelope's ``target``/``tls_verified`` fields.

        Shared by every handler so the loopback-suppression and config-vs-flag TLS logic has a
        single source of truth.
        """
        target = self.display_url if not self.is_loopback else None
        tls_verified = False if self.insecure_source is not None else None
        return target, tls_verified


def emit_usage_error(message: str, *, json_mode: bool = False) -> NoReturn:
    """Print a usage error and exit non-zero.

    Module-level so callers with no live :class:`~hassette.cli.client.HassetteCLIClient` — like
    ``run``, which starts the server directly and never talks to it over HTTP — can format a usage
    error the same way :meth:`~hassette.cli.client.HassetteCLIClient.error_usage` does. ``run`` has
    no ``--json`` flag today and always calls this with the default ``json_mode=False``; once one is
    added, its command function can pass through ``ctx.json_mode`` to get full parity with every
    other command's ``--json`` handling.
    """
    if json_mode:
        _write_json_error(None, message)
    else:
        # escape(): a usage error interpolates values the operator controls — a file
        # path, an --app key, an --instance name. Rich reads square brackets as markup, so an
        # unescaped "[/bold]" in any of them raises MarkupError instead of printing the error.
        cli_output.stderr_console.print(f"[bold red]Usage error:[/bold red] {escape(message)}", highlight=False)
    sys.exit(EXIT_FAILURE)


def _write_json_error(
    status: int | None,
    detail: str,
    debug_extra: dict[str, Any] | None = None,
    target: str | None = None,
    tls_verified: bool | None = None,
    outcomes: list[Any] | None = None,
) -> None:
    """Write a JSON error document to stdout."""
    doc: dict[str, Any] = {"error": True, "status": status, "detail": detail}
    if outcomes is not None:
        doc["outcomes"] = outcomes
    if target is not None:
        doc["target"] = target
    if tls_verified is not None:
        doc["tls_verified"] = tls_verified
    if debug_extra:
        doc["debug"] = debug_extra
    sys.stdout.write(json.dumps(doc) + "\n")
    sys.stdout.flush()
