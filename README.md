# SmartZone read and write MCP server

An [MCP](https://modelcontextprotocol.io) server that lets Claude and other MCP clients look up
**and change** devices on a Ruckus Virtual SmartZone controller. For lookups only, use the
read-only [smartzone-mcp](https://github.com/cfhawaii/smartzone-mcp) instead.

This is an unofficial project. It is not affiliated with or supported by Ruckus Networks.

> **Warning:** a wrong change can disconnect clients, access points or switches. Try it on a lab
> controller or an unused port first. You use it at your own risk.

## Tools

| Tool | What it does |
| --- | --- |
| `list_aps`, `get_ap` | Access points and their status |
| `list_switches`, `get_switch` | ICX switches and their status |
| `list_clients` | Clients on Wi-Fi, AP Ethernet ports or switch ports |
| `list_wlans`, `get_wlan` | WLANs and their settings, with passphrases hidden |
| `list_switch_ports`, `get_switch_port` | Switch ports, their live status and settings |
| `reboot_ap` | **Changes:** reboots one AP |
| `update_wlan` | **Changes:** name, SSID, description, on/off, VLAN, passphrase, hidden SSID, client isolation, client limit |
| `set_switch_port` | **Changes:** name, on/off, PoE, untagged and tagged VLANs, speed |

## What has been tested

On Virtual SmartZone High Scale 7.2.0 (public API v14_0):

- **On a real controller:** the lookups, the previews of all three change tools, rebooting an
  R770 AP, and changing a port name on an ICX7150 switch.
- **Only against a simulated controller:** the other port settings and all WLAN changes.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.11 or later if needed)
- A SmartZone controller with public API v14_0, and network access to it
- An admin account that can change APs, WLANs and switches

## Setup

1. Clone this repository, then create your credentials file in its folder:

   ```bash
   cp .env.example .env
   chmod 600 .env
   ```

2. Edit `.env`:

   | Variable | Value |
   | --- | --- |
   | `SZ_HOST` | Controller address, such as `https://smartzone.example.com:8443` |
   | `SZ_USERNAME` | Admin username |
   | `SZ_PASSWORD` | Admin password, in single quotes |
   | `SZ_VERIFY_TLS` | Optional. `true` checks the controller's certificate (see Security) |

3. Add the server to your client, replacing `/path/to/smartzone-rw-mcp` with the full path of
   the folder.

   **Claude Code**

   ```bash
   claude mcp add --scope user smartzone-rw -- uv --directory /path/to/smartzone-rw-mcp run --env-file .env smartzone_rw.py
   ```

   **Claude Desktop**, in `claude_desktop_config.json`. If Claude can't find `uv`, use the
   full path that `which uv` prints.

   ```json
   {
     "mcpServers": {
       "smartzone-rw": {
         "command": "uv",
         "args": ["--directory", "/path/to/smartzone-rw-mcp", "run", "--env-file", ".env", "smartzone_rw.py"]
       }
     }
   }
   ```

4. Restart the client. After changing `.env`, restart it again.

On macOS, the client may also need permission under System Settings > Privacy & Security >
Local Network.

## How changes work

- Without `confirm=true`, a change tool changes nothing and returns a preview.
- With it, the tool sends the change. For WLANs and ports, it then reads the settings back and
  reports anything that differs from the preview.
- **`confirm` is not a lock:** the AI model sets it. Keep your client's approval prompt on for
  `reboot_ap`, `update_wlan` and `set_switch_port`.
- After a port change, the live port status can show the old value for about 30 seconds.

## Security

- **Limited requests:** apart from signing in, the server can only send the requests listed in
  `READS` and `WRITABLE` in `smartzone_rw.py`. None of them creates or deletes anything.
- **Certificate checks are off by default,** because many controllers use a self-signed
  certificate. Without them, someone able to intercept your network traffic could capture the
  admin password. If your controller has a trusted certificate, set `SZ_VERIFY_TLS=true`.
- **Data goes to your MCP client:** results include device names, MAC and IP addresses,
  serial numbers and usernames, and the client passes them to its AI model. So does a new Wi-Fi
  passphrase that you ask it to set.
- **Sign-in failures:** the server stops after one rejected sign-in, so that it doesn't lock
  the account. Correct `.env` and restart it.

## License

[MIT](LICENSE)
