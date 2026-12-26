"""Read local bridge health and counters. Do not print message or account data."""
from pathlib import Path
import json
import time
import os
import sys

if not sys.platform.startswith("linux"):
    raise SystemExit("This health check is for Linux only.")
p = Path.home() / 'wechat-state' / 'heartbeat.json'
h = json.loads(p.read_text())
age = time.time() - h['timestamp']
if not isinstance(h.get('pid'), int) or h['pid'] <= 0:
    raise SystemExit('Invalid heartbeat PID')
os.kill(h['pid'], 0)
keys = ('wechat_logged_in','muse_connected','muse_backend','queue_pending',
        'queue_ambiguous','outbound_queue','outbound_ambiguous','outbound_in_flight')
print('age_seconds', round(age, 1), {k:h.get(k) for k in keys})
print('has_error', bool(h.get('last_safe_error')))
healthy = (-5 <= age < 90 and h.get('ok') is True and
           h.get('wechat_logged_in') is True and h.get('muse_connected') is True and
           h.get('muse_backend') == 'gadget' and not h.get('last_safe_error'))
exit_code = 0 if healthy else 1

w = Path.home() / 'wechat-state' / 'wechat'
def read(name, default):
    p = w / (name + '.json')
    return json.loads(p.read_text()) if p.exists() else default
seen = read('seen_ids', [])
delivered = read('inbound_delivered', [])
records = read('outbound_seen', {})
sent = [v for k,v in records.items() if k.startswith('assistant:') and
        isinstance(v,dict) and v.get('state') == 'sent']
print('seen, delivered, sent:',len(seen),len(delivered),len(sent))
if len(seen)==len(delivered)==len(sent)==1 and len(records)==1:
    diff = (w/'outbound_seen.json').stat().st_mtime - (w/'seen_ids.json').stat().st_mtime
    if diff >= 0:
        print('approximate bridge seconds:',round(diff, 2))

raise SystemExit(exit_code)
