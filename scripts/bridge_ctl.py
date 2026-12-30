"""Linux only. Use probe, login, then run with the pinned bridge package."""
import asyncio
import fcntl
import hashlib
import logging
import os
import runpy
import sys
import uuid
from pathlib import Path
from wechat_muse_bridge.config import Settings
from wechat_muse_bridge.ilink_client import IlinkApi, load_ilink_session, login_with_qr
from wechat_muse_bridge.runtime import make_muse_client

os.umask(0o077)
base = Path.home() / 'wechat-state'
if base.is_symlink() or not base.is_dir() or base.stat().st_mode & 0o077:
    raise SystemExit("Expected a private ~/wechat-state directory")
os.chdir(base)
lock = (base / 'bridge.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
if (base / 'muse/rejected.json').exists():
    raise SystemExit('Gadget rejected')
env = dict(line.split('=', 1) for line in Path('bridge.env').read_text().splitlines() if line)
if set(env) != {'MUSE_SESSION_ID', 'MUSE_BACKEND', 'DEVICE_TOOLS', 'MCP_ENABLED',
                'BRIDGE_DEBUG', 'PUSH_PORT'}:
    raise SystemExit('Review bridge.env keys before starting')
uuid.UUID(env['MUSE_SESSION_ID'])
env.update(BRIDGE_STATE_DIR=str(base), MUSE_CREDENTIALS_DIR=str(base/'muse'),
           WECHAT_OWNER_IDS='')
cfg = Settings.from_env(env)
if cfg.muse_backend != 'gadget' or cfg.device_tools_enabled or cfg.mcp_switch_enabled or cfg.debug or cfg.push_port:
    raise SystemExit('Unexpected settings')

async def probe():
    logging.disable(logging.CRITICAL)
    client = make_muse_client(cfg)
    async def drain():
        async for _ in client.events():
            pass
    t = asyncio.create_task(drain())
    try:
        await client.wait_connected(timeout=45)
        await asyncio.sleep(3)
        if t.done() or not client.connected:
            raise RuntimeError('Subscription ended')
        print('Muse subscription OK')
    finally:
        client.stop()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        await client.close()

async def login():
    if Path('wechat/session.json').exists() or Path('owner.id').exists():
        raise SystemExit('Existing login detected')
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit('Use an interactive, private SSH terminal for login')
    api = IlinkApi(base_url=cfg.wechat_api_base_url)
    try:
        s = await login_with_qr(api=api, state_dir=base, timeout_s=480)
    finally:
        await api.close()
    owner = s.suggested_owner_id
    if not owner or ',' in owner or any(c.isspace() for c in owner):
        raise SystemExit('No valid owner ID, do not start')
    with Path('owner.id').open('x') as f:
        f.write(owner + '\n')
    print('One owner pinned')

def run():
    owner = Path('owner.id').read_text().strip()
    s = load_ilink_session(base)
    if not s or not s.bot_token or not owner or owner != s.suggested_owner_id:
        raise SystemExit('Owner or session mismatch')
    conf = Settings.from_env(dict(env, WECHAT_OWNER_IDS=owner))
    if conf.wechat_owner_ids != frozenset([owner]):
        raise SystemExit('Invalid allowlist')
    module = base / 'reply_recovery.py'
    if (module.is_symlink() or hashlib.sha256(module.read_bytes()).hexdigest()
            != '0f39e73b6a87012d840d82a06eeb519b067119f6f5033d4e4c746e600086b0d7'):
        raise SystemExit('Reply recovery version mismatch')
    run_service = runpy.run_path(str(module))['run_service']
    return asyncio.run(run_service(conf))

if sys.argv[1:] == ['probe']:
    asyncio.run(probe())
elif sys.argv[1:] == ['login']:
    asyncio.run(login())
elif sys.argv[1:] == ['run']:
    raise SystemExit(run())
else:
    raise SystemExit('Choose probe, login or run')
