"""Check an add-on upgrade under a real Supervisor and Home Assistant, in a throwaway container.

Starts Home Assistant's own add-on development container, installs the released add-on in it, pairs Home Assistant
with it, upgrades to a new image, and checks that the pairing, tokens, account, backups, rollback and a fresh install
behave. It takes several minutes and up to 6 GB of memory, and needs Docker on an amd64 Linux host:

    mise run addon-upgrade-check                         # the released version to one built from this checkout
    mise run addon-upgrade-check --image <add-on image>  # to that image instead
    mise run addon-upgrade-check --addon-repo <path>     # with the add-on folder from a local hassette-addon checkout
    mise run addon-upgrade-check --keep                  # leave it running, at http://127.0.0.1:17123
    mise run addon-upgrade-check down                    # remove it

The containers, volumes and network are named ``hassette-addon-check*`` and are removed at the end. The images, several
GB of them, stay in the host's Docker for the next run.
"""

import asyncio
import fcntl
import io
import json
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any, cast

import aiohttp
from cyclopts import App

from hassette.core.owned_state_snapshot import snapshot_path_for
from hassette.web.auth.store import AUTH_DB_FILENAME

NAME = "hassette-addon-check"
REGISTRY_NAME = f"{NAME}-registry"
DEVCONTAINER_IMAGE = "ghcr.io/home-assistant/devcontainer:6-apps"
REGISTRY_IMAGE = "registry:2"
BUILT_IMAGE = f"{NAME}/addon"
REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = Path(tempfile.gettempdir()) / f"{NAME}.lock"
# On the host; start_container() maps them to the ports used inside.
HA_PORT, REGISTRY_PORT, HASSETTE_PORT = 17123, 17500, 17126
HA_URL = f"http://127.0.0.1:{HA_PORT}"
DIRECT_URL = f"http://127.0.0.1:{HASSETTE_PORT}"
SLUG = "local_hassette"
IMAGE_PATH = "nodejsmith/hassette-addon"
# Inside the container. The registry is the one publish() reaches from the host on REGISTRY_PORT.
ADDON_DIR = "/mnt/supervisor/apps/local/hassette"
ADDON_CONFIG_DIR = f"/mnt/supervisor/app_configs/{SLUG}"
HA_CONFIG_DIR = "/mnt/supervisor/homeassistant"
INNER_IMAGE = f"localhost:5000/{IMAGE_PATH}"
ADDON_REPO = "https://github.com/NodeJSmith/hassette-addon.git"
# The latest release, not the version the system tests pin: it's what users have.
INTEGRATION_ZIP = "https://github.com/NodeJSmith/hass-hassette/releases/latest/download/hassette.zip"
# Of the example app that docker/addon/seed adds to an empty config folder; "running" while that app runs.
APP_SENSOR = "sensor.example_app_status"
HA_USER, HA_PASSWORD = "check", "check-password"
ACCOUNT = {"username": "checker", "password": "a-long-check-password"}
VOLUMES = {"docker": "/var/lib/docker", "containerd": "/var/lib/containerd", "supervisor": "/mnt/supervisor"}
NR_OPEN = Path("/proc/sys/fs/nr_open")
# The container is privileged and runs systemd, and these units change settings of the host's kernel (on WSL,
# unregistering binfmt handlers breaks running Windows programs for the whole machine).
MASKED_UNITS = (
    "systemd-binfmt.service",
    "proc-sys-fs-binfmt_misc.automount",
    "proc-sys-fs-binfmt_misc.mount",
    "systemd-sysctl.service",
    "systemd-modules-load.service",
    "systemd-udevd.service",
    "systemd-udev-trigger.service",
    "systemd-timesyncd.service",
)


class StepError(Exception):
    """A command failed, or something didn't happen in time."""


def run_bytes(*cmd: str, check: bool = True, stdin: bytes | None = None, timeout: float = 600) -> bytes:
    """Run a command and return its stdout.

    Raises:
        StepError: It ran out of time, or it failed and ``check`` is true.
    """
    shown = " ".join(cmd)[:300]
    try:
        done = subprocess.run(cmd, check=False, input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise StepError(f"{shown} took more than {timeout:.0f} s") from exc
    if check and done.returncode:
        raise StepError(f"{shown} failed ({done.returncode}): {done.stderr.decode()[-2000:]}")
    return done.stdout


def run(*cmd: str, **kwargs: Any) -> str:
    return run_bytes(*cmd, **kwargs).decode()


def inner(*cmd: str, **kwargs) -> str:
    return run("docker", "exec", "-i", NAME, *cmd, **kwargs)


def down() -> None:
    """Remove everything a run made."""
    run("docker", "rm", "-f", "-v", REGISTRY_NAME, NAME, check=False)
    for volume in VOLUMES:
        run("docker", "volume", "rm", "-f", f"{NAME}-{volume}", check=False)
    run("docker", "network", "rm", NAME, check=False)


def start_container() -> None:
    """Start the development container, with the registry beside it, and wait for its Docker."""
    nr_open = NR_OPEN.read_text().strip()
    run("docker", "network", "create", NAME)
    args = ["docker", "run", "-d", "--name", NAME, "--hostname", "addon-check", "--network", NAME, "--privileged"]
    args += ["--cgroupns=private", "--memory=6g", "--cpus=6", "--mount", "type=tmpfs,target=/tmp"]
    args += ["-e", "container=docker", "-e", "SUPERVISOR_CHANNEL=stable"]
    for volume, target in VOLUMES.items():
        args += ["-v", f"{NAME}-{volume}:{target}"]
    for unit in MASKED_UNITS:
        args += ["-v", f"/dev/null:/etc/systemd/system/{unit}:ro"]
    for host, target in ((HA_PORT, 80), (REGISTRY_PORT, 5000), (HASSETTE_PORT, 8126)):
        args += ["-p", f"127.0.0.1:{host}:{target}"]
    run(*args, DEVCONTAINER_IMAGE)
    try:
        run("docker", "run", "-d", "--name", REGISTRY_NAME, "--network", f"container:{NAME}", REGISTRY_IMAGE)
        inner("timeout", "90", "bash", "-c", "until docker info >/dev/null 2>&1; do sleep 1; done")
    finally:
        # systemd raises this as it boots, and it's the host's setting too
        inner("sh", "-c", f"echo {nr_open} > {NR_OPEN}", check=False)


def load_image(image: str) -> None:
    """Copy an image from the host's Docker, so the inner one doesn't download it again."""
    if not run("docker", "image", "ls", "-q", image).strip():
        run("docker", "pull", "-q", image)
    copy = 'docker save "$1" | docker exec -i "$2" docker load'
    run("bash", "-o", "pipefail", "-c", copy, "bash", image, NAME, timeout=300)


def load_images() -> None:
    info = json.loads(run("curl", "-fsS", "--max-time", "20", "https://version.home-assistant.io/stable.json"))
    images = info["images"]
    wanted = [f"{images['core'].format(machine='qemux86-64')}:{info['homeassistant']['qemux86-64']}"]
    wanted += [
        f"{images[part].format(arch='amd64')}:{info[part]}"
        for part in ("supervisor", "cli", "audio", "dns", "observer", "multicast")
    ]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(load_image, wanted))


def put_tar(dest: str, files: dict[str, bytes]) -> None:
    """Replace ``dest`` inside the container with ``files``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    script = f"mkdir -p {dest} && find {dest} -mindepth 1 -delete && tar -x -C {dest}"
    inner("sh", "-c", script, stdin=buffer.getvalue())


def publish(image: str, version: str) -> None:
    """Push an add-on image, as ``version``, to the registry the inner Docker pulls it from.

    Supervisor only installs and updates by pulling, so an unreleased image needs a registry.
    """
    target = f"127.0.0.1:{REGISTRY_PORT}/{IMAGE_PATH}:{version}"
    # Supervisor reads the version from this label
    run("docker", "build", "-t", target, "-", stdin=f"FROM {image}\nLABEL io.hass.version={version}\n".encode())
    run("docker", "push", target)
    run("docker", "rmi", target)


def place_addon(addon_repo: Path, ref: str, version: str) -> None:
    """Put the add-on folder from ``addon_repo`` at ``ref`` in the local store, as ``version`` from our registry."""
    archive = run_bytes("git", "-C", str(addon_repo), "archive", ref, "hassette", timeout=60)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                with cast("IO[bytes]", tar.extractfile(member)) as extracted:
                    files[member.name.removeprefix("hassette/")] = extracted.read()
    lines = []
    for line in files["config.yaml"].decode().splitlines():
        if line.startswith("version:"):
            line = f'version: "{version}"'
        elif line.startswith("image:"):
            line = f"image: {INNER_IMAGE}"
        lines.append(line)
    files["config.yaml"] = ("\n".join(lines) + "\n").encode()
    put_tar(ADDON_DIR, files)


class HomeAssistant:
    def __init__(self, http: aiohttp.ClientSession, token: str) -> None:
        self.http = http
        self.token = token

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def ws(self, command: str, reply_within: float = 60, **fields: Any) -> Any:
        async with self.http.ws_connect(f"{HA_URL}/api/websocket", max_msg_size=0) as ws:
            await ws.receive_json(timeout=reply_within)
            await ws.send_json({"type": "auth", "access_token": self.token})
            if (reply := await ws.receive_json(timeout=reply_within))["type"] != "auth_ok":
                raise RuntimeError(f"Home Assistant refused the token: {reply}")
            await ws.send_json({"id": 1, "type": command, **fields})
            reply = await ws.receive_json(timeout=reply_within)
        if not reply["success"]:
            raise RuntimeError(f"{command} {fields.get('endpoint', '')}: {reply['error']}")
        return reply["result"]

    async def supervisor(self, method: str, endpoint: str, data: dict | None = None, timeout: float = 60) -> Any:
        extra = {} if data is None else {"data": data}
        # timeout is Home Assistant's limit for Supervisor's answer, so wait a little longer for its own
        return await self.ws(
            "supervisor/api", reply_within=timeout + 5, endpoint=endpoint, method=method, timeout=timeout, **extra
        )

    async def entry(self) -> dict | None:
        entries = await self.ws("config_entries/get", domain="hassette")
        return entries[0] if entries else None

    async def flows(self) -> list[dict]:
        return [f for f in await self.ws("config_entries/flow/progress") if f["handler"] == "hassette"]

    async def confirm_flow(self, flow_id: str) -> dict:
        return await self.post(f"/api/config/config_entries/flow/{flow_id}", {})

    async def post(self, path: str, body: dict) -> Any:
        async with self.http.post(f"{HA_URL}{path}", json=body, headers=self.headers) as resp:
            resp.raise_for_status()
            return await read_body(resp)

    async def sidebar(self, method: str, path: str, json_body: Any = None) -> tuple[int, Any]:
        """Request ``path`` the way the add-on's sidebar panel does, through ingress."""
        session = (await self.supervisor("post", "/ingress/session", {}))["session"]
        info = await self.supervisor("get", f"/addons/{SLUG}/info")
        url = f"{HA_URL}{info['ingress_url'].rstrip('/')}{path}"
        async with self.http.request(method, url, json=json_body, cookies={"ingress_session": session}) as resp:
            return resp.status, await read_body(resp)


async def read_body(resp: aiohttp.ClientResponse) -> Any:
    return await resp.json() if resp.content_type == "application/json" else await resp.text()


async def direct(http: aiohttp.ClientSession, path: str, token: str | None = None) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with http.get(f"{DIRECT_URL}{path}", headers=headers) as resp:
        return resp.status


async def until(what: str, probe: Callable[[], Awaitable[Any]], timeout: float = 120) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            if last := await probe():
                return last
        except (aiohttp.ClientError, RuntimeError, TimeoutError, StepError, LookupError, ValueError) as exc:
            last = exc  # not there yet, such as a file or an announcement while the add-on restarts
        await asyncio.sleep(1)
    raise StepError(f"Gave up waiting for {what}: {last!r}")


async def happens(probe: Callable[[], Awaitable[Any]], timeout: float = 90) -> tuple[bool, str]:
    """Whether ``probe`` comes true in time, and what it last said if not."""
    try:
        await until("it", probe, timeout)
    except StepError as exc:
        return False, str(exc)
    return True, ""


async def onboard(http: aiohttp.ClientSession) -> str:
    async def ready() -> bool:
        async with http.get(f"{HA_URL}/api/onboarding") as resp:
            return resp.status == 200 and "json" in resp.content_type

    await until("Home Assistant", ready, 600)
    client = f"{HA_URL}/"
    user = {"name": "Check", "username": HA_USER, "password": HA_PASSWORD, "client_id": client, "language": "en"}
    async with http.post(f"{HA_URL}/api/onboarding/users", json=user) as resp:
        resp.raise_for_status()
        code = (await resp.json())["auth_code"]
    form = {"grant_type": "authorization_code", "code": code, "client_id": client}
    async with http.post(f"{HA_URL}/auth/token", data=form) as resp:
        resp.raise_for_status()
        ha = HomeAssistant(http, (await resp.json())["access_token"])
    for step in ("core_config", "analytics"):
        async with http.post(f"{HA_URL}/api/onboarding/{step}", headers=ha.headers) as resp:
            resp.raise_for_status()
    body = {"client_id": client, "redirect_uri": client}
    async with http.post(f"{HA_URL}/api/onboarding/integration", json=body, headers=ha.headers) as resp:
        resp.raise_for_status()
    return await ha.ws("auth/long_lived_access_token", client_name="check", lifespan=1)


def install_integration() -> None:
    """Put the released hassette integration in Home Assistant's config, before its first start."""
    archive = run_bytes("curl", "-fsSL", "--retry", "3", "--max-time", "60", INTEGRATION_ZIP, timeout=260)
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        files = {name: zipped.read(name) for name in zipped.namelist() if not name.endswith("/")}
    put_tar(f"{HA_CONFIG_DIR}/custom_components/hassette", files)


def install_requirements() -> None:
    """Install the integration's requirements now, with retries.

    Home Assistant does it on the first announcement otherwise, and a stalled download there loses the Discovered card.
    """
    manifest = json.loads(inner("cat", f"{HA_CONFIG_DIR}/custom_components/hassette/manifest.json"))
    constraints = "/usr/src/homeassistant/homeassistant/package_constraints.txt"
    command = ["timeout", "30", "uv", "pip", "install", "--quiet", "--index-strategy", "unsafe-first-match"]
    command += ["--constraint", constraints, *manifest["requirements"]]
    for _ in range(4):
        try:
            inner("docker", "exec", "homeassistant", *command)
        except StepError as exc:
            print(f"  retrying: {exc}", flush=True)
        else:
            return
    raise StepError("Couldn't install the integration's requirements")


class Checks:
    """Prints each result as it lands and remembers the failures."""

    def __init__(self) -> None:
        self.failed: list[str] = []

    def expect(self, what: str, ok: bool, detail: Any = "") -> None:
        print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  [{detail}]" if not ok else ""), flush=True)
        if not ok:
            self.failed.append(what)


class Lab:
    """The running stack, as the checks use it."""

    def __init__(self, http: aiohttp.ClientSession, ha: HomeAssistant, checks: Checks) -> None:
        self.http = http
        self.ha = ha
        self.checks = checks
        self.reauth_seen = False
        self.reauth_watcher: asyncio.Task[None] | None = None

    async def watch_reauth(self) -> None:
        """Note if Home Assistant ever asks for a new token, even for a moment. One sighting fails every later check."""
        while True:
            try:
                if any(flow["context"]["source"] == "reauth" for flow in await self.ha.flows()):
                    self.reauth_seen = True
            except (aiohttp.ClientError, RuntimeError, TimeoutError, TypeError):
                pass  # one missed look; TypeError is aiohttp's for a websocket that closed instead of answering
            await asyncio.sleep(0.5)

    async def expect_integration_connected(self, when: str) -> None:
        """Check the integration takes up the announced token by itself, and can connect with it."""

        async def has_announced_token() -> bool:
            # ask it to poll now, not within its next 30 s
            await self.ha.post("/api/services/homeassistant/update_entity", {"entity_id": APP_SENSOR})
            return integration_token() == announced_token()

        async def connected() -> bool:
            entry = await self.ha.entry()
            states = {state["entity_id"]: state["state"] for state in await self.ha.ws("get_states")}
            return entry is not None and entry["state"] == "loaded" and states.get(APP_SENSOR) == "running"

        expect = self.checks.expect
        expect(f"the integration has the announced token {when}", *await happens(has_announced_token))
        entry = await self.ha.entry()
        if entry is not None:
            # It keeps its last good data for a while after losing hassette, so only a new connection proves anything.
            await self.ha.post(f"/api/config/config_entries/entry/{entry['entry_id']}/reload", {})
        expect(f"the integration connects {when}", *await happens(connected))
        watching = self.reauth_watcher is not None and not self.reauth_watcher.done()
        expect("Home Assistant never asked for a new token", watching and not self.reauth_seen)

    async def info(self) -> dict:
        return await self.ha.supervisor("get", f"/addons/{SLUG}/info")

    async def serving(self, version: str) -> None:
        async def probe() -> bool:
            if (await self.info())["version"] != version:
                return False
            async with self.http.get(f"{DIRECT_URL}/api/health/live") as resp:
                return resp.status == 200

        await until(f"hassette {version}", probe, 180)

    async def sidebar_json(self, method: str, path: str, body: Any = None) -> Any:
        status, reply = await self.ha.sidebar(method, path, body)
        if status >= 400:
            raise RuntimeError(f"{method} {path} through the sidebar: {status} {reply}")
        return reply


def config_file(path: str) -> str:
    return f"{ADDON_CONFIG_DIR}/{path}"


def exists(path: str) -> bool:
    return inner("sh", "-c", f"test -e {path} && echo yes || echo no").strip() == "yes"


def addon_token() -> str:
    """The token in the add-on's account database."""
    database = f"/config/data/{AUTH_DB_FILENAME}"
    script = (
        "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
        "print(c.execute(\"SELECT addon_secret FROM api_tokens WHERE role = 'addon'\").fetchone()[0])"
    )
    return inner("docker", "exec", f"app_{SLUG}", "/app/.venv/bin/python", "-c", script, database).strip()


def announced_token() -> str:
    """The token Supervisor holds for Home Assistant."""
    messages = json.loads(inner("cat", "/mnt/supervisor/discovery.json"))["discovery"]
    return messages[0]["config"]["auth_token"]


def integration_token() -> str:
    """The token Home Assistant's integration has stored."""
    entries = json.loads(inner("cat", f"{HA_CONFIG_DIR}/.storage/core.config_entries"))["data"]["entries"]
    return next(entry for entry in entries if entry["domain"] == "hassette")["data"]["api_token"]


async def check_upgrade(lab: Lab, addon_repo: Path, new_version: str, script_token: str | None) -> str:
    """Update, and return the slug of the backup the update made.

    ``script_token`` is a token made before the update, or None when the released version has no accounts (before 0.74).
    """
    print(f"Upgrade to {new_version}", flush=True)
    old = announced_token()
    place_addon(addon_repo, "HEAD", new_version)
    await lab.ha.supervisor("post", "/store/reload")
    await lab.ha.supervisor("post", f"/store/addons/{SLUG}/update", {"backup": True}, timeout=300)
    await lab.serving(new_version)
    [backup] = (await lab.ha.supervisor("get", "/backups"))["backups"]
    expect = lab.checks.expect
    expect("the account database has the old token", addon_token() == old)
    expect("Supervisor still announces the old token", announced_token() == old)
    expect("a script with the old token still gets in", await direct(lab.http, "/api/apps", old) == 200)
    expect("no token gets 401", await direct(lab.http, "/api/apps") == 401)
    status, page = await lab.ha.sidebar("GET", "/")
    expect("the sidebar opens the web UI", status == 200 and "<html" in page, status)
    expect("the sidebar needs no sign-in", (await lab.ha.sidebar("GET", "/api/apps"))[0] == 200)
    await lab.expect_integration_connected("after the upgrade")
    expect("its token is unchanged", integration_token() == old)
    if script_token is not None:
        expect("the account is still there", await signs_in(lab))
        expect("a token made before the upgrade still works", await direct(lab.http, "/api/apps", script_token) == 200)
    return backup["slug"]


async def signs_in(lab: Lab) -> bool:
    """Whether the account's username and password work on the direct port."""
    async with lab.http.post(f"{DIRECT_URL}/api/auth/session", json=ACCOUNT) as resp:
        return resp.status == 200


async def check_account(lab: Lab) -> str:
    """Create the account from the sidebar and return an API token made there."""
    print("Create the account", flush=True)
    expect = lab.checks.expect
    async with lab.http.get(f"{DIRECT_URL}/api/auth/status") as resp:
        expect("the direct port asks for a setup code", (await resp.json())["setup_code_required"] is True)
    status = await lab.sidebar_json("GET", "/api/auth/status")
    expect("the sidebar doesn't", status == {"account_exists": False, "setup_code_required": False}, status)
    async with lab.http.post(f"{DIRECT_URL}/api/auth/setup", json=ACCOUNT) as resp:
        expect("the direct port refuses setup without the code", resp.status == 401, resp.status)
    await lab.sidebar_json("POST", "/api/auth/setup", ACCOUNT)
    expect("the new account signs in on the direct port", await signs_in(lab))
    token = (await lab.sidebar_json("POST", "/api/auth/tokens", {"name": "script"}))["token"]
    expect("a token made in the sidebar works", await direct(lab.http, "/api/apps", token) == 200)
    return token


async def check_replace(lab: Lab, script_token: str) -> None:
    print("Replace the add-on's token", flush=True)
    expect = lab.checks.expect
    old = addon_token()
    await lab.sidebar_json("POST", "/api/auth/addon-token/replace")
    new = addon_token()
    expect("there is a new token", new != old)
    expect("Supervisor announces it", announced_token() == new)
    expect("the old one is refused", await direct(lab.http, "/api/apps", old) == 401)
    expect("other tokens still work", await direct(lab.http, "/api/apps", script_token) == 200)
    await lab.expect_integration_connected("after the replacement")


async def check_backup(lab: Lab, script_token: str) -> None:
    print("Back up, change everything, restore", flush=True)
    expect = lab.checks.expect
    backup = await lab.ha.supervisor("post", "/backups/new/partial", {"addons": [SLUG]}, timeout=120)
    path = f"/mnt/supervisor/backup/{backup['slug']}.tar"
    inside = inner("sh", "-c", f"tar -xOf {path} {SLUG}.tar.gz | tar -tz").split()
    names = {name.rsplit("/", 1)[-1] for name in inside}
    snapshot = snapshot_path_for(Path(AUTH_DB_FILENAME)).name
    expect("it has the account database's safe copy", snapshot in names, sorted(names))
    live = {name for name in names if name.startswith(AUTH_DB_FILENAME)}
    expect("it leaves the live one out", not live, live)

    backed_up = addon_token()
    for token in await lab.sidebar_json("GET", "/api/auth/tokens"):
        if token["name"] == "script":
            await lab.sidebar_json("DELETE", f"/api/auth/tokens/{token['id']}")
    expect("the revoked token is refused", await direct(lab.http, "/api/apps", script_token) == 401)
    await lab.sidebar_json("POST", "/api/auth/addon-token/replace")
    await lab.expect_integration_connected("before the restore")

    version = (await lab.info())["version"]
    await lab.ha.supervisor("post", f"/backups/{backup['slug']}/restore/partial", {"addons": [SLUG]}, timeout=300)
    await lab.serving(version)
    expect("the add-on's token is back", addon_token() == backed_up)
    expect("the revoked token works again", await direct(lab.http, "/api/apps", script_token) == 200)
    expect("the account is back", await signs_in(lab))
    await lab.expect_integration_connected("after the restore")


async def check_roll_back(lab: Lab, released_version: str, backup: str, old_token: str) -> None:
    """Restore the backup the update made, as someone unhappy with the new version would.

    ``old_token`` is the one announced before the update.
    """
    print(f"Go back to {released_version} from the backup the update made", flush=True)
    await lab.ha.supervisor("post", f"/backups/{backup}/restore/partial", {"addons": [SLUG]}, timeout=300)
    await lab.serving(released_version)

    async def announced() -> bool:
        return announced_token() == old_token

    await until("the old version to announce its token", announced, 60)
    lab.checks.expect("the token from before the update works", await direct(lab.http, "/api/apps", old_token) == 200)
    await lab.expect_integration_connected("after going back")


async def check_fresh_install(lab: Lab, version: str) -> None:
    print(f"Fresh install of {version}", flush=True)
    entry = await lab.ha.entry()
    if entry is None:
        raise StepError("Home Assistant has no hassette entry to remove")
    url = f"{HA_URL}/api/config/config_entries/entry/{entry['entry_id']}"
    had_files = exists(config_file("data"))
    await lab.ha.supervisor("post", f"/addons/{SLUG}/uninstall", {"remove_config": True}, timeout=120)
    async with lab.http.delete(url, headers=lab.ha.headers) as resp:
        resp.raise_for_status()
    lab.checks.expect("uninstalling removed its files", had_files and not exists(config_file("data")))
    await install(lab, version)
    await pair(lab)
    await lab.expect_integration_connected("after a fresh install")
    await check_account(lab)


async def install(lab: Lab, version: str) -> None:
    await lab.ha.supervisor("post", f"/store/addons/{SLUG}/install", timeout=300)
    await lab.ha.supervisor("post", f"/addons/{SLUG}/options", {"network": {"8126/tcp": 8126}})
    await lab.ha.supervisor("post", f"/addons/{SLUG}/start", timeout=120)
    await lab.serving(version)


async def pair(lab: Lab) -> None:
    """Confirm the Discovered card, as a user does."""

    async def discovered() -> dict | None:
        return next((flow for flow in await lab.ha.flows() if flow["context"]["source"] == "hassio"), None)

    flow = await until("the Discovered card", discovered, 60)
    result = await lab.ha.confirm_flow(flow["flow_id"])
    lab.checks.expect("the Discovered card pairs Home Assistant", result["type"] == "create_entry", result)


def print_logs() -> None:
    """Print the end of Supervisor's, Home Assistant's and the add-on's logs, which ``down`` deletes."""
    for name in ("hassio_supervisor", "homeassistant", f"app_{SLUG}"):
        print(f"\n== {name}\n" + inner("sh", "-c", f"docker logs --tail 40 {name} 2>&1", check=False))


def released_addon(addon_repo: Path) -> tuple[str, str]:
    """The add-on repo's current version, and the commit that released it."""
    config = (addon_repo / "hassette" / "config.yaml").read_text()
    match = re.search(r'^version: "(.+)"$', config, re.MULTILINE)
    if match is None:
        raise StepError("No version in the add-on's config.yaml")
    # -S lists the commits that added or removed the line, newest first
    log = run("git", "-C", str(addon_repo), "log", "--format=%H", "-S", match[0], "--", "hassette/config.yaml")
    return match[1], log.split()[-1]


def next_minor(version: str) -> str:
    """The version to call the new image, whatever it holds: Supervisor only offers an update to a higher one."""
    major, minor, *_ = version.split(".")
    return f"{major}.{int(minor) + 1}.0"


def build_image() -> str:
    """Build the add-on image from this checkout, on the Dockerfile's default Python, as a release is."""
    base = f"{NAME}/base"
    run("docker", "build", "-t", base, str(REPO_ROOT), timeout=1200)
    dockerfile = str(REPO_ROOT / "docker" / "addon" / "Dockerfile")
    args = ["--build-arg", f"BASE_IMAGE={base}", "--build-arg", "VERSION=dev"]
    run("docker", "build", "-f", dockerfile, *args, "-t", BUILT_IMAGE, str(REPO_ROOT))
    return BUILT_IMAGE


async def run_checks(addon_repo: Path, released_version: str, released_ref: str, new_version: str) -> list[str]:
    checks = Checks()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as http:
        lab = Lab(http, HomeAssistant(http, await onboard(http)), checks)
        install_requirements()
        print(f"Install the released add-on, {released_version}", flush=True)
        place_addon(addon_repo, released_ref, released_version)
        await lab.ha.supervisor("post", "/store/reload")
        await install(lab, released_version)
        await pair(lab)
        lab.reauth_watcher = asyncio.create_task(lab.watch_reauth())
        await lab.expect_integration_connected("with the released version")

        # Each step builds on the ones before: the account and its token, then the update's backup.
        old_token = announced_token()
        has_accounts = exists(config_file(f"data/{AUTH_DB_FILENAME}"))
        script_token = await check_account(lab) if has_accounts else None
        if script_token is None:
            print(f"Not checking that an account survives: {released_version} has no account database", flush=True)
        update_backup = await check_upgrade(lab, addon_repo, new_version, script_token)
        if script_token is None:
            script_token = await check_account(lab)
        await check_replace(lab, script_token)
        await check_backup(lab, script_token)
        await check_roll_back(lab, released_version, update_backup, old_token)
        await check_fresh_install(lab, new_version)
        lab.reauth_watcher.cancel()
    return checks.failed


app = App(help=__doc__)


@app.default
def main(*, image: str | None = None, addon_repo: str = ADDON_REPO, keep: bool = False) -> None:
    """Upgrade the released add-on to a new image and check what matters to a user.

    Args:
        image: The add-on image to upgrade to. One is built from this checkout by default.
        addon_repo: Where to clone hassette-addon from. Its HEAD is the new version's add-on folder.
        keep: Leave everything running afterwards. The next run, or ``down``, removes it.
    """
    started = time.monotonic()
    # `finally` below runs for these too, as when the terminal closes
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: sys.exit(1))
    with LOCK_FILE.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Another add-on upgrade check is running")
        try:
            failed = check_image(image, addon_repo)
        except StepError as exc:
            sys.exit(f"Stopped: {exc}")
        finally:
            if not keep:
                down()
    print(f"{len(failed)} failed" if failed else "Everything passed", f"in {time.monotonic() - started:.0f} s")
    sys.exit(1 if failed else 0)


def check_image(image: str | None, addon_repo_url: str) -> list[str]:
    """Start the stack, run every check, and return the ones that failed."""
    down()
    if image is None:
        print("Building the add-on image from this checkout", flush=True)
        image = build_image()
    elif image.startswith("ghcr.io/"):
        # a tag such as :main may have moved since the host last pulled it
        run("docker", "pull", "-q", image)
    with tempfile.TemporaryDirectory() as tmp:
        addon_repo = Path(tmp) / "addon"
        run("git", "clone", "-q", addon_repo_url, str(addon_repo), timeout=60)
        released_version, released_ref = released_addon(addon_repo)
        new_version = next_minor(released_version)
        print(f"Starting Home Assistant, to upgrade {released_version} to {image} as {new_version}", flush=True)
        start_container()
        install_integration()
        with ThreadPoolExecutor(3) as pool:
            jobs = [
                pool.submit(load_images),
                pool.submit(publish, f"ghcr.io/{IMAGE_PATH}:{released_version}", released_version),
                pool.submit(publish, image, new_version),
            ]
            for job in jobs:
                job.result()
        run("docker", "exec", "-d", NAME, "bash", "-c", "supervisor_run >/var/log/supervisor_run.log 2>&1")
        try:
            failed = asyncio.run(run_checks(addon_repo, released_version, released_ref, new_version))
        except Exception:
            print_logs()
            raise
        if failed:
            print_logs()
        return failed


app.command(down)

if __name__ == "__main__":
    app()
