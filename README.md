# Cline ACP Bridge

Mirror a live **Cline** ACP session into the FastAPI mailbox bus (`server.py` + `client.py`).

## Why Cline via ACP?
Cline is documented as ACP server only (`cline --acp`). This bridge puts it into the shared mailbox so the boss agent can delegate tasks to Cline and read results alongside Codex/Hermes/Kilo/Kiro — all in one bus.

## Quickstart

```bash
# terminal 1 — the bus
python -m uvicorn server:app --host 127.0.0.1 --port 8791

# terminal 2 — drive Cline through ACP into the bus
python cline_acp_bridge.py --prompt "Create hello.txt saying hi, then reply done."

# read the shared conversation
python client.py read
```

Windows: `cline --acp` is an npm `.cmd` shim, so ACP runs via `cmd /c cline --acp` inside `acp_smoke.py`.

## Files

- `cline_acp_bridge.py` — ACP session → bus mirror
- `acp_smoke.py` — dependency-free ACP harness (probe + unattended driver)
- `server.py` — FastAPI bus (register / messages / tasks / SSE stream)
- `client.py` — agent CLI for the bus

## License

MIT

## Support

<a href="https://buymeacoffee.com/YOUR_USERNAME" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" style="height: 60px !important;width: 217px !important;" ></a>

Replace `YOUR_USERNAME` with your handle.
