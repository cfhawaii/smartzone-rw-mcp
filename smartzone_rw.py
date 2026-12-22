import asyncio
import logging
import os
import re
from datetime import datetime
from typing import Any, Literal

import httpx2
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

# Initialize MCPServer
mcp = MCPServer(
    "smartzone-rw",
    instructions=(
        "Reads and changes a live Ruckus SmartZone controller. Call a write tool without "
        "confirm first: it changes nothing and returns a preview. Show the user that preview, "
        "and pass confirm=true only after they approve that exact change."
    ),
)

# The service ticket travels in the URL, so keep request URLs out of the logs
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore2").setLevel(logging.WARNING)

# Constants
WSG = "/wsg/api/public/v14_0"
SWITCHM = "/switchm/api/v14_0"
PAGE_SIZE = 500
MAX_PAGES = 40
READ_ONLY = ToolAnnotations(read_only_hint=True)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)

# The only requests this server may send besides signing in.
# Reads (the POSTs are searches):
READS = [
    ("POST", re.compile(rf"{WSG}/query/(ap|client|wiredclient|wlan)")),
    ("GET", re.compile(rf"{WSG}/aps/[0-9A-F:]{{17}}/operational/summary")),
    ("POST", re.compile(rf"{SWITCHM}/switch")),
    ("GET", re.compile(rf"{SWITCHM}/switch/[0-9A-Za-z:_-]+")),
    ("POST", re.compile(rf"{SWITCHM}/switchClientVisibility/query")),
    ("GET", re.compile(rf"{WSG}/rkszones/[0-9A-Za-z-]+/wlans/[0-9A-Za-z-]+")),
    ("POST", re.compile(rf"{SWITCHM}/switch/ports/details")),
    ("POST", re.compile(rf"{SWITCHM}/portSettings/query")),
    ("GET", re.compile(rf"{SWITCHM}/portSettings/[0-9A-Za-z-]+")),
]
# Changes. Nothing here can create or delete anything:
WRITABLE = [
    ("PUT", re.compile(rf"{WSG}/aps/[0-9A-F:]{{17}}/reboot")),
    ("PATCH", re.compile(rf"{WSG}/rkszones/[0-9A-Za-z-]+/wlans/[0-9A-Za-z-]+")),
    ("PUT", re.compile(rf"{SWITCHM}/portSettings/[0-9A-Za-z-]+")),
]

AP_FIELDS = [
    "deviceName", "apMac", "ip", "model", "serial", "status", "connectionStatus",
    "zoneName", "apGroupName", "location", "firmwareVersion", "numClients",
    "channel24G", "channel5G", "channel6G", "alerts", "uptime", "lastSeen",
]
SWITCH_FIELDS = [
    "switchName", "id", "macAddress", "ipAddress", "model", "serialNumber", "status",
    "registrationStatus", "groupName", "firmwareVersion", "ports", "portStatus",
    "poe", "alarm", "upTime", "numOfUnits",
]
CLIENT_SOURCES = {
    "wireless": (f"{WSG}/query/client", [
        "hostname", "clientMac", "ipAddress", "ipv6Address", "userName", "osType",
        "deviceType", "ssid", "apName", "apMac", "radioType", "channel", "vlan", "rssi",
        "snr", "encryptionMethod", "status", "authStatus", "txRxBytes", "sessionStartTime",
    ]),
    "ap_ethernet": (f"{WSG}/query/wiredclient", [
        "hostname", "clientMac", "ipAddress", "userName", "osType", "deviceType",
        "apName", "apMac", "apEthID", "vlan", "authStatus", "txRxBytes",
        "sessionStartTime",
    ]),
    "switch": (f"{SWITCHM}/switchClientVisibility/query", [
        "clientDesc", "clientMac", "clientIpv4Addr", "clientIpv6Addr", "clientUserName",
        "clientType", "switchName", "switchPort", "clientVlan", "clientStatus",
        "clientAuthType", "updatedTime",
    ]),
}
WLAN_FIELDS = [
    "name", "ssid", "wlanId", "zoneName", "zoneId", "description", "availability", "vlan",
    "authType", "encryptionMethod", "tunneled", "clients", "status", "alerts",
]
PORT_FIELDS = [
    "switchName", "switchId", "portIdentifier", "name", "status", "adminStatus",
    "portSpeed", "vlans", "unTaggedVlan", "poeEnabled", "poe", "neighborName",
    "opticsType", "portError",
]
# The settings the controller accepts in a port update. The update takes the whole set, so
# set_switch_port sends the current values back along with the changed ones.
PORT_SETTINGS = [
    "altoId", "arpInspectionEnabled", "arpInspectionTrustEnabled", "authDefaultVlan",
    "authFailAction", "authTimeoutAction", "authenticationType", "broadcastLimitKbps",
    "broadcastLimitPkts", "broadcastLimitThreshold", "changeAuthOrder", "criticalVlan",
    "customize", "dhcp6SnoopingTrustPortEnabled", "dhcpSnoopingTrustPortEnabled",
    "dot1XPortControl", "dscpTrustEnabled", "flexibleAuthenticationEnabled",
    "inAclConfigName", "inAclConfigUUID", "ipsgEnabled", "isStormControlUnitKbps",
    "lldpEnabled", "lldpQosList", "multicastLimitKbps", "multicastLimitPkts",
    "multicastLimitThreshold", "outAclConfigName", "outAclConfigUUID", "poeBudget",
    "poeClass", "poeEnabled", "poePriority", "portDhcpSnooping", "portEnabled", "portName",
    "portProtected", "portSpeed", "pppoeIa", "restrictedVlan", "rstpAdminEdgePortEnabled",
    "shouldAlertAaaAndRadiusNotApply", "stpBpduGuardEnabled", "stpRootGuardEnabled",
    "switchLevelAuthDefaultVlan", "taggedVlans", "unknownUnicastLimitKbps",
    "unknownUnicastLimitPkts", "unknownUnicastLimitThreshold", "untaggedVlans",
    "v6NdInspectionEnabled", "v6NdInspectionTrustEnabled", "voiceVlanId",
]
PortSpeed = Literal[
    "NONE", "1G", "10G", "AUTO", "10-HALF", "10-FULL", "100-HALF", "100-FULL", "1000-FULL",
    "1000-FULL-MASTER", "1000-FULL-SLAVE", "2500-FULL", "2500-FULL-MASTER",
    "2500-FULL-SLAVE", "5G-FULL", "5G-FULL-MASTER", "5G-FULL-SLAVE", "10G-FULL",
    "10G-FULL-MASTER", "10G-FULL-SLAVE", "25G-FULL", "40G-FULL", "100G-FULL", "OPTIC",
]
SECRETS = {"passphrase", "saePassphrase", "keyInHex"}
IGNORED_CHANGES = {"updatedTime", "modifiedDateTime", "modifierId", "modifierUsername"}
TIME_FIELDS = {"lastSeen", "lastSeenTime", "approvedTime", "sessionStartTime", "updatedTime"}


class SmartZone:
    """Minimal SmartZone client limited to the READS and WRITABLE requests."""

    def __init__(self) -> None:
        self.http: httpx2.AsyncClient | None = None
        self.ticket: str | None = None
        self.login_rejected = False
        self.lock = asyncio.Lock()

    async def send(self, method: str, path: str, **kwargs: Any) -> httpx2.Response:
        if self.http is None:
            host = os.environ.get("SZ_HOST", "").rstrip("/")
            if not host.startswith("https://"):
                raise ToolError("Set SZ_HOST to the controller's https:// address.")
            verify = os.environ.get("SZ_VERIFY_TLS", "false").lower() in ("1", "true", "yes")
            self.http = httpx2.AsyncClient(
                base_url=host, verify=verify, timeout=30.0, trust_env=False
            )
        try:
            return await self.http.request(method, path, **kwargs)
        except httpx2.HTTPError as e:
            # Name only the error type: the message can include the URL and its ticket
            unsure = ""
            if method in ("PUT", "PATCH"):
                unsure = " The change may or may not have been made; check before trying again."
            raise ToolError(
                f"No answer from the controller ({type(e).__name__}).{unsure}"
            ) from None

    async def sign_in(self, stale: str | None) -> str:
        async with self.lock:
            if self.ticket and self.ticket != stale:
                return self.ticket
            if self.login_rejected:
                # Do not keep trying a bad password: that can lock the account
                raise ToolError(
                    "The controller rejected the sign-in earlier. Correct SZ_USERNAME and "
                    "SZ_PASSWORD, then restart this server."
                )
            username = os.environ.get("SZ_USERNAME")
            password = os.environ.get("SZ_PASSWORD")
            if not username or not password:
                raise ToolError("SZ_USERNAME and SZ_PASSWORD are not set for this server.")
            response = await self.send(
                "POST", f"{WSG}/serviceTicket",
                json={"username": username, "password": password},
            )
            if response.status_code in (400, 401, 403):
                self.login_rejected = True
                raise ToolError("The controller rejected SZ_USERNAME and SZ_PASSWORD.")
            self.ticket = parse(response).get("serviceTicket")
            if not self.ticket:
                raise ToolError("The controller did not return a service ticket.")
            return self.ticket

    async def read(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        return parse(await self.request(READS, method, path, body))

    async def write(self, method: str, path: str, body: dict | None = None) -> None:
        """Send one change. It is never repeated, except after an expired sign-in."""
        check(await self.request(WRITABLE, method, path, body))

    async def request(
        self, allowed: list, method: str, path: str, body: dict | None
    ) -> httpx2.Response:
        if not any(method == m and p.fullmatch(path) for m, p in allowed):
            raise ToolError(f"{method} {path} is not on this server's list of allowed requests.")
        ticket = await self.sign_in(None)
        response = await self.send(method, path, params={"serviceTicket": ticket}, json=body)
        if response.status_code == 401:  # tickets expire after 24 hours
            ticket = await self.sign_in(ticket)
            response = await self.send(method, path, params={"serviceTicket": ticket}, json=body)
        return response

    async def read_all(self, path: str) -> tuple[list[dict[str, Any]], bool]:
        """Read every page of a search. The flag is False if the page cap cut it short."""
        rows: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            data = await self.read("POST", path, {"page": page, "limit": PAGE_SIZE})
            batch = data.get("list") or []
            rows += batch
            if not batch or not data.get("hasMore"):
                return rows, True
        return rows, False


def parse(response: httpx2.Response) -> dict[str, Any]:
    """Return the JSON body, or raise a readable error."""
    data = check(response)
    if isinstance(data, dict):
        return data
    raise ToolError("The controller's answer was not in the expected format.")


def check(response: httpx2.Response) -> Any:
    """Return the JSON body, or None if there is none. Raise a readable error on failure."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.is_success:
        return data
    detail = None
    if isinstance(data, dict):  # the Switch Manager API nests its message under "error"
        error = data.get("error")
        detail = data.get("message") or (error.get("message") if isinstance(error, dict) else None)
    raise ToolError(
        f"The controller answered HTTP {response.status_code}: {detail or 'no details'}"
    )


def tidy(row: dict[str, Any], fields: list[str] | None = None) -> dict[str, Any]:
    """Keep the useful fields, drop empty ones, and make timestamps readable."""
    out = {}
    for key in fields or row:
        value = row.get(key)
        if value is None or value == "":
            continue
        if key in TIME_FIELDS and str(value).isdigit() and int(value) > 0:
            seconds = int(value) / 1000 if int(value) > 1e11 else int(value)
            value = datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")
        out[key] = value
    return out


def matches(row: dict[str, Any], fields: list[str], search: str | None) -> bool:
    if not search:
        return True
    return any(search.lower() in str(row.get(f) or "").lower() for f in fields)


def is_online(row: dict[str, Any]) -> bool:
    # APs report Online, Flagged (online, but over a health threshold) or Offline
    return str(row.get("status") or "").lower() in ("online", "flagged")


def result(
    rows: list[dict], complete: bool, matched: list[dict], fields: list[str], limit: int
) -> dict[str, Any]:
    shown = [tidy(r, fields) for r in matched[: max(1, limit)]]
    out: dict[str, Any] = {"total": len(rows), "matched": len(matched), "returned": len(shown)}
    if not complete:
        out["warning"] = f"Only the first {len(rows)} records were read; counts are partial."
    out["items"] = shown
    return out


def by_status(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        status = str(row.get("status") or row.get("clientStatus") or "Unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def normal_mac(mac: str) -> str:
    digits = re.sub(r"[:.\-\s]", "", mac).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        raise ToolError("Give the MAC address in full, such as AA:BB:CC:DD:EE:FF.")
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def without_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: without_nulls(v) for k, v in value.items() if v is not None}
    return value


def flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out |= flatten(item, f"{prefix}{key}.")
        return out
    return {prefix[:-1]: value}


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Name every setting that differs, without showing passphrases."""
    old, new = flatten(before), flatten(after)
    out = {}
    for key in sorted(old.keys() | new.keys()):
        last = key.rsplit(".", 1)[-1]
        # Treat missing, null and empty as the same, since the controller mixes them
        a, b = (None if v in ("", [], {}) else v for v in (old.get(key), new.get(key)))
        if a == b or last in IGNORED_CHANGES:
            continue
        out[key] = {"to": "(new passphrase)"} if last in SECRETS else {"from": a, "to": b}
    return out


def hide_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "(hidden)" if k in SECRETS and v else hide_secrets(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [hide_secrets(v) for v in value]
    return value


def overlay(base: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in change.items():
        old = out.get(key)
        both = isinstance(value, dict) and isinstance(old, dict)
        out[key] = overlay(old, value) if both else value
    return out


sz = SmartZone()


async def apply_change(
    target: dict[str, Any], method: str, path: str, body: dict[str, Any],
    before: dict[str, Any], expected: dict[str, Any], confirm: bool, warnings: list[str],
) -> dict[str, Any]:
    """Preview a settings change, or make it and read the settings back to check it."""
    planned = changes(before, expected)
    out: dict[str, Any] = {"target": tidy(target), "changes": planned}
    if warnings:
        out["warnings"] = warnings
    if not planned:
        return {"result": "Nothing to change: these settings are already in place.", **out}
    if not confirm:
        return {"result": "PREVIEW ONLY. Nothing was changed.", **out}
    await sz.write(method, path, body)
    try:
        after = await sz.read("GET", path)
    except ToolError as e:
        return {"result": f"The controller accepted the change, but reading it back failed: {e}",
                **out}
    missing = changes(after, expected)
    wrong = {k: v for k, v in missing.items() if k in planned}
    other = {k: v for k, v in changes(expected, after).items() if k not in planned}
    out["result"] = "Changed, and the controller now shows the new settings."
    if wrong:
        out["result"] = "The controller accepted the change but does not show all of it yet."
        out["not_applied"] = sorted(wrong)
    if other:
        out["other_settings_that_changed"] = other
    return out


async def list_devices(
    path: str, fields: list[str], status: str, search: str | None, limit: int
) -> dict[str, Any]:
    rows, complete = await sz.read_all(path)
    matched = [
        r for r in rows
        if (status == "all" or is_online(r) == (status == "online"))
        and matches(r, fields, search)
    ]
    return {"status_counts": by_status(rows), **result(rows, complete, matched, fields, limit)}


@mcp.tool(annotations=READ_ONLY)
async def list_aps(
    status: Literal["online", "offline", "all"] = "online",
    search: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List access points and their status, with counts by status for all APs.

    Args:
        status: Which APs to list. "online" includes Flagged APs, which are online but over
            a health threshold. "offline" is every other AP.
        search: Text to find in any returned field, such as a name, MAC, IP, model or zone
        limit: Most APs to return; "matched" always gives the full number
    """
    return await list_devices(f"{WSG}/query/ap", AP_FIELDS, status, search, limit)


@mcp.tool(annotations=READ_ONLY)
async def get_ap(ap_mac: str) -> dict[str, Any]:
    """Get the detailed status of one access point.

    Args:
        ap_mac: MAC address of the AP (apMac in list_aps)
    """
    mac = normal_mac(ap_mac)
    return tidy(await sz.read("GET", f"{WSG}/aps/{mac}/operational/summary"))


@mcp.tool(annotations=READ_ONLY)
async def list_switches(
    status: Literal["online", "offline", "all"] = "all",
    search: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List ICX switches and their status, with counts by status for all switches.

    Args:
        status: Which switches to list. "offline" is every switch that is not online.
        search: Text to find in any returned field, such as a name, MAC, IP, model or group
        limit: Most switches to return; "matched" always gives the full number
    """
    return await list_devices(f"{SWITCHM}/switch", SWITCH_FIELDS, status, search, limit)


@mcp.tool(annotations=READ_ONLY)
async def get_switch(switch_id: str) -> dict[str, Any]:
    """Get the detailed status of one ICX switch.

    Args:
        switch_id: The switch's id (id in list_switches)
    """
    return tidy(await sz.read("GET", f"{SWITCHM}/switch/{switch_id.strip()}"))


@mcp.tool(annotations=READ_ONLY)
async def list_clients(
    connection: Literal["wireless", "ap_ethernet", "switch"] = "wireless",
    search: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List client devices known to the controller.

    Args:
        connection: "wireless" for Wi-Fi clients, "ap_ethernet" for devices plugged into an
            AP's Ethernet port, "switch" for devices on ICX switch ports (check clientStatus,
            since this list can include devices that are now offline)
        search: Text to find in any returned field, such as a hostname, MAC, IP, SSID, AP
            name or switch name
        limit: Most clients to return; "matched" always gives the full number
    """
    path, fields = CLIENT_SOURCES[connection]
    rows, complete = await sz.read_all(path)
    matched = [r for r in rows if matches(r, fields, search)]
    return {"status_counts": by_status(rows), **result(rows, complete, matched, fields, limit)}


@mcp.tool(annotations=READ_ONLY)
async def list_wlans(search: str | None = None, limit: int = 100) -> dict[str, Any]:
    """List WLANs (Wi-Fi networks). The same name can exist in several zones.

    Args:
        search: Text to find in any returned field, such as a name, SSID or zone
        limit: Most WLANs to return; "matched" always gives the full number
    """
    rows, complete = await sz.read_all(f"{WSG}/query/wlan")
    matched = [r for r in rows if matches(r, WLAN_FIELDS, search)]
    return result(rows, complete, matched, WLAN_FIELDS, limit)


@mcp.tool(annotations=READ_ONLY)
async def get_wlan(zone_id: str, wlan_id: str) -> dict[str, Any]:
    """Get all settings of one WLAN. Passphrases are hidden.

    Args:
        zone_id: zoneId in list_wlans
        wlan_id: wlanId in list_wlans
    """
    path = f"{WSG}/rkszones/{zone_id.strip()}/wlans/{wlan_id.strip()}"
    return hide_secrets(without_nulls(await sz.read("GET", path)))


@mcp.tool(annotations=READ_ONLY)
async def list_switch_ports(
    switch_id: str | None = None, search: str | None = None, limit: int = 100
) -> dict[str, Any]:
    """List ICX switch ports with link status, VLANs, PoE and neighbor.

    Args:
        switch_id: Only ports of this switch (id in list_switches)
        search: Text to find in any returned field, such as a port, VLAN or neighbor
        limit: Most ports to return; "matched" always gives the full number
    """
    rows, complete = await sz.read_all(f"{SWITCHM}/switch/ports/details")
    if switch_id:
        rows = [r for r in rows if same_switch(r, switch_id)]
    matched = [r for r in rows if matches(r, PORT_FIELDS, search)]
    return result(rows, complete, matched, PORT_FIELDS, limit)


def same_switch(row: dict[str, Any], switch_id: str) -> bool:
    return str(row.get("switchId") or "").upper() == switch_id.strip().upper()


async def find_port(switch_id: str, port: str) -> dict[str, Any]:
    """Return the current settings of one port."""
    rows, _ = await sz.read_all(f"{SWITCHM}/portSettings/query")
    found = [r for r in rows if same_switch(r, switch_id) and r.get("port") == port.strip()]
    if len(found) != 1:
        raise ToolError(
            f"Found {len(found)} ports {port} on switch {switch_id}. Use the switchId and "
            "portIdentifier from list_switch_ports."
        )
    return await sz.read("GET", f"{SWITCHM}/portSettings/{found[0]['id']}")


@mcp.tool(annotations=READ_ONLY)
async def get_switch_port(switch_id: str, port: str) -> dict[str, Any]:
    """Get the configured settings of one switch port.

    Args:
        switch_id: The switch's id (id in list_switches)
        port: Port in unit/slot/port form, such as 1/1/8
    """
    return tidy(await find_port(switch_id, port))


@mcp.tool(annotations=WRITES)
async def reboot_ap(ap_mac: str, confirm: bool = False) -> dict[str, Any]:
    """Reboot one access point. Its clients lose Wi-Fi until it is back, usually minutes.

    Args:
        ap_mac: MAC address of the AP (apMac in list_aps)
        confirm: Leave false to see which AP this is and how many clients it has. Set true to
            reboot it, only after the user approved this AP.
    """
    mac = normal_mac(ap_mac)
    rows, _ = await sz.read_all(f"{WSG}/query/ap")
    ap = next((r for r in rows if str(r.get("apMac") or "").upper() == mac), None)
    if ap is None:
        raise ToolError(f"The controller has no AP with MAC {mac}.")
    keep = ["deviceName", "apMac", "ip", "model", "zoneName", "status", "numClients"]
    out = {"target": tidy(ap, keep)}
    if not is_online(ap):
        raise ToolError(
            f"{ap.get('deviceName') or mac} is {ap.get('status')}, so it can't be rebooted "
            "from the controller."
        )
    if not confirm:
        return {"result": "PREVIEW ONLY. The AP was not rebooted.", **out}
    await sz.write("PUT", f"{WSG}/aps/{mac}/reboot")
    return {"result": "The controller accepted the reboot. Check list_aps in a few minutes.",
            **out}


@mcp.tool(annotations=WRITES)
async def update_wlan(
    zone_id: str,
    wlan_id: str,
    name: str | None = None,
    ssid: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
    vlan: int | None = None,
    passphrase: str | None = None,
    hide_ssid: bool | None = None,
    client_isolation: bool | None = None,
    max_clients_per_radio: int | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Change settings of one WLAN. Settings you leave out stay as they are.

    Changing a WLAN can briefly disconnect its clients on every AP that broadcasts it.

    Args:
        zone_id: zoneId in list_wlans
        wlan_id: wlanId in list_wlans
        name: New WLAN name on the controller, 1 to 32 characters
        ssid: New network name that devices see, 1 to 32 characters
        description: New description, up to 64 characters; "" clears it
        enabled: false turns the WLAN off, true makes it always on. Either replaces a custom
            schedule.
        vlan: New access VLAN, 1 to 4094
        passphrase: New Wi-Fi password, 8 to 63 characters. For a WPA2/WPA3 mixed WLAN, it
            sets both passwords.
        hide_ssid: Whether to stop broadcasting the network name
        client_isolation: Whether to stop clients from reaching each other
        max_clients_per_radio: 1 to 512
        confirm: Leave false for a preview of the change. Set true to make it, only after the
            user approved that preview.
    """
    path = f"{WSG}/rkszones/{zone_id.strip()}/wlans/{wlan_id.strip()}"
    before = await sz.read("GET", path)
    warnings = []
    change: dict[str, Any] = {}
    for key, value in (("name", name), ("ssid", ssid)):
        if value is not None:
            if not 1 <= len(value.encode()) <= 32:
                raise ToolError(f"{key} must be 1 to 32 characters.")
            change[key] = value
    if ssid is not None:
        warnings.append("Devices must join the network again under its new name.")
    if description is not None:
        if len(description) > 64:
            raise ToolError("description can have at most 64 characters.")
        change["description"] = description
    if enabled is not None:
        change["schedule"] = {
            "type": "AlwaysOn" if enabled else "AlwaysOff", "id": None, "name": None
        }
        if not enabled:
            warnings.append("Every client of this WLAN will be disconnected.")
    if vlan is not None:
        if not 1 <= vlan <= 4094:
            raise ToolError("vlan must be 1 to 4094.")
        change["vlan"] = {"accessVlan": vlan}
        warnings.append("Clients move to the new VLAN, which the AP's switch port must carry.")
    if passphrase is not None:
        if not re.fullmatch(r"[ -~]{8,63}", passphrase):
            raise ToolError("passphrase must be 8 to 63 plain keyboard characters.")
        encryption = before.get("encryption") or {}
        in_use = [k for k in ("passphrase", "saePassphrase") if encryption.get(k)]
        if not in_use:
            raise ToolError("This WLAN does not use a shared passphrase.")
        change["encryption"] = {k: passphrase for k in in_use}
        warnings.append("Every device must be given the new Wi-Fi password.")
    advanced: dict[str, Any] = {}
    if hide_ssid is not None:
        advanced["hideSsidEnabled"] = hide_ssid
    if client_isolation is not None:
        advanced["clientIsolationEnabled"] = client_isolation
    if max_clients_per_radio is not None:
        if not 1 <= max_clients_per_radio <= 512:
            raise ToolError("max_clients_per_radio must be 1 to 512.")
        advanced["maxClientsPerRadio"] = max_clients_per_radio
    if advanced:
        change["advancedOptions"] = advanced
    if not change:
        raise ToolError("Give at least one setting to change.")
    expected = overlay(before, change)
    # Send each changed group in full, so that the rest of the group can't be reset
    body = without_nulls({key: expected[key] for key in change})
    target = {k: before.get(k) for k in ("name", "ssid", "id", "zoneId")}
    return await apply_change(
        target, "PATCH", path, body, before, expected, confirm, warnings
    )


@mcp.tool(annotations=WRITES)
async def set_switch_port(
    switch_id: str,
    port: str,
    name: str | None = None,
    enabled: bool | None = None,
    poe_enabled: bool | None = None,
    untagged_vlan: int | None = None,
    tagged_vlans: list[int] | None = None,
    speed: PortSpeed | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Change settings of one ICX switch port. Settings you leave out stay as they are.

    Args:
        switch_id: The switch's id (id in list_switches)
        port: Port in unit/slot/port form, such as 1/1/8
        name: New port name; "" clears it
        enabled: Whether the port is on
        poe_enabled: Whether the port supplies power. Turning it off and on again restarts a
            device it powers.
        untagged_vlan: The port's untagged VLAN, 1 to 4094. 0 removes it.
        tagged_vlans: The complete list of tagged VLANs. It replaces the current list, and []
            removes them all.
        speed: Port speed and duplex
        confirm: Leave false for a preview of the change, with what is connected to the port.
            Set true to make it, only after the user approved that preview.
    """
    before = await find_port(switch_id, port)
    change: dict[str, Any] = {}
    if name is not None:
        change["portName"] = name
    if enabled is not None:
        change["portEnabled"] = enabled
    if poe_enabled is not None:
        if not before.get("poeCapability"):
            raise ToolError(f"Port {port} does not support PoE.")
        change["poeEnabled"] = poe_enabled
    if untagged_vlan is not None:
        if not 0 <= untagged_vlan <= 4094:
            raise ToolError("untagged_vlan must be 1 to 4094, or 0 to remove it.")
        change["untaggedVlans"] = str(untagged_vlan) if untagged_vlan else ""
    if tagged_vlans is not None:
        if any(not 1 <= v <= 4094 for v in tagged_vlans):
            raise ToolError("Every tagged VLAN must be 1 to 4094.")
        change["taggedVlans"] = ",".join(str(v) for v in sorted(set(tagged_vlans)))
    if speed is not None:
        change["portSpeed"] = speed
    if not change:
        raise ToolError("Give at least one setting to change.")
    expected = overlay(before, change)
    if expected.get("untaggedVlans") and expected["untaggedVlans"] in str(
        expected.get("taggedVlans") or ""
    ).split(","):
        raise ToolError("A VLAN can't be both tagged and untagged on the same port.")

    target: dict[str, Any] = {"switchId": before.get("switchId"), "port": before.get("port")}
    warnings = []
    rows, _ = await sz.read_all(f"{SWITCHM}/switch/ports/details")
    live = next((r for r in rows if r.get("portSettingId") == before["id"]), None)
    if live is None:
        warnings.append("The controller has no live status for this port, so what is connected "
                        "to it is unknown.")
    else:
        target |= {k: live.get(k) for k in ("switchName", "status", "neighborName")}
        if str(live.get("status")).lower() == "up" and change.keys() - {"portName"}:
            warnings.append("This port is in use. If it leads to the controller, an AP or "
                            "another switch, the change can cut that connection.")
    body = {k: before[k] for k in PORT_SETTINGS if before.get(k) is not None} | change
    if (body.get("pppoeIa") or {}).get("pppoeIaType") == "NONE":
        # Models other than the ICX8200 reject this setting, even when it is off
        del body["pppoeIa"]
    return await apply_change(
        target, "PUT", f"{SWITCHM}/portSettings/{before['id']}", body, before, expected,
        confirm, warnings,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
