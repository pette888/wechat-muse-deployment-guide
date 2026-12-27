"""Local interactive pairing of a NEW gadget. Run in the Windows BLE environment."""
import ctypes as ct
import hashlib
import json
import logging
from pathlib import Path
import queue
import sys
import threading
import time
import uuid
import winreg

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import v6_vault as vault

KIT = Path(r"D:\MuseBridge\tools\muse-ble")
PAIR = KIT / "pair"
CONTROL = vault.PRIVATE / "confirmed"
READY = CONTROL / "ready.flag"
DONE = CONTROL / "done.flag"
CANCEL = CONTROL / "cancel.flag"


def mark(step):
    (CONTROL / (step+".flag")).touch(exist_ok=True)


def started():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,RADIO) as key:
        if winreg.QueryInfoKey(key)[0]!=1:
            return False
        path=RADIO.split("Enum" + chr(92))[-1]+chr(92)+winreg.EnumKey(key,0)
    cfg=ct.WinDLL("cfgmgr32")
    dev,flags,issue=ct.c_uint32(),ct.c_uint32(),ct.c_uint32()
    if cfg.CM_Locate_DevNodeW(ct.byref(dev),ct.c_wchar_p(path),0):
        return False
    if cfg.CM_Get_DevNode_Status(ct.byref(flags),ct.byref(issue),dev,0):
        return False
    return bool(flags.value & 8) and issue.value==0

TRANSPORT = "usb:8087:0033"
RADIO = r"SYSTEM\CurrentControlSet\Enum\USB\VID_8087&PID_0033"
TIMEOUT = 150


def binding():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, RADIO) as key:
        if winreg.QueryInfoKey(key)[0] != 1:
            raise ValueError("ambiguous radio")
        with winreg.OpenKey(key, winreg.EnumKey(key,0)) as child:
            return winreg.QueryValueEx(child,"Service")[0].lower()


def verify_kit():
    manifest=json.loads((Path(__file__).with_name("v6_pair_hashes.json")).read_text("utf8"))
    actual=[PAIR/"pair_bumble.py", *(PAIR/"musegadget").glob("*.py")]
    sums={p.relative_to(PAIR).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
          for p in actual}
    if sums!=manifest:
        raise ValueError("unexpected kit")
    sys.path.append(str(PAIR))
    import pair_bumble as kit
    if Path(kit.__file__).resolve()!=PAIR/"pair_bumble.py":
        raise ValueError("unexpected library")
    import musegadget
    if Path(musegadget.__file__).resolve()!=PAIR/"musegadget"/"__init__.py":
        raise ValueError("unexpected SDK")
    kit.tls.client_context()
    return kit


def provision(kit, ident, creds, commit):
    if (creds.api_url_v2 not in ("",vault.API) or creds.noise_host not in ("",vault.HOST)
            or DONE.exists() or CANCEL.exists()):
        raise kit.ProvisionFailed("auth_failed")
    mark("verifying")
    vms,status=kit.muse_api.fetch_vms_with_status(creds.access_token,vault.API)
    if status!=200 or not vms:
        raise kit.ProvisionFailed("auth_failed")
    vm=vault.select(vms,creds.preferred_vm_id,kit.muse_api.vm_session_id)
    # The simulation never persists a refresh token, SDK token, username or private log.
    record=dict(purpose="alpha-v6-simulation",node=ident.setup_node_id,
                vm=kit.muse_api.vm_session_id(vm),session=str(uuid.uuid4()),
                access=creds.access_token)
    def persist():
        if CANCEL.exists() or DONE.exists():
            return False
        vault.save(record)
        return True
    if not commit(persist):
        raise kit.ProvisionFailed("error_storage")


def advertise(kit, token, status, abort, *, destination=None):
    ident=kit.identity.Identity(kit.identity.generate_mac())
    pairing=kit.PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id,
                mac=ident.mac,firmware_version=kit.__version__,sdk_token=token)
    transport=kit.BumbleTransport(ident.ble_name,on_write=lambda b:controller.on_write(b),
                    on_disconnect=lambda:controller.on_disconnect(),transport_name=TRANSPORT)
    completed=threading.Event()
    def finish():
        completed.set()
        threading.Timer(1.5,transport.stop).start()
    def authorize(creds,commit):
        if destination is None:
            return provision(kit,ident,creds,commit)
        from release_runtime import bind
        def active(save):
            return commit(lambda: not (abort.is_set() or CANCEL.exists() or DONE.exists()) and save())
        return bind(kit,ident,creds,active,token,destination)
    controller=kit.SetupController(pairing=pairing,identity=ident,version=kit.__version__,
        transport=transport,network=kit.PcNetwork(),
        provision=authorize,on_complete=finish)
    def watchdog():
        announced=False
        end=time.monotonic()+TIMEOUT
        while not completed.wait(.5):
            if not announced and getattr(transport._device,"is_advertising",False):
                announced=True
                mark("broadcast")
                status.put("已开始广播。请在手机 Muse 中添加 "+ident.ble_name+"。\n请核对名称并确认。如询问网络请选择当前连接。")
            if abort.is_set() or CANCEL.exists() or time.monotonic()>=end:
                transport.stop()
                break
    mark("opening")
    status.put("正在打开蓝牙设备，请等待广播成功提示。")
    controller.start()
    threading.Thread(target=watchdog,daemon=True).start()
    try:
        transport.run()
    finally:
        controller.stop()
    return completed.is_set() and (destination.path if destination else vault.VAULT).exists()


def main(destination=None, *, title="Alpha V6 · 独立正式设备"):
    global CONTROL, READY, DONE, CANCEL
    if destination:
        CONTROL=destination.path.parent/"pairing"
        if not destination.path.exists():
            CONTROL.mkdir(exist_ok=True)
        READY,DONE,CANCEL=[CONTROL/name for name in ("ready.flag","done.flag","cancel.flag")]
    target=destination.path if destination else vault.VAULT
    import tkinter as tk
    logging.disable(logging.CRITICAL)
    vault.clean_environment()
    vault.private_dir(CONTROL)
    kit=verify_kit()
    if not started() or binding()!="bthusb" or any(p.exists() for p in (READY,DONE,CANCEL,target)):
        raise ValueError("guard")
    if vault.protect(vault.protect(b"test"),True)!=b"test":
        raise ValueError("DPAPI")
    if sys.argv[1:]==["--check"]:
        print("BLE SDK, original driver, TLS, DPAPI, fresh profile OK")
        return
    if sys.argv[1:] and not destination:
        raise ValueError()
    root=tk.Tk()
    root.title(title if destination else "Alpha V6 · 独立模拟设备")
    root.attributes("-topmost",True)
    tk.Label(root,text=("正式配对，将加密保存 SDK 与刷新凭据" if destination else "仅配对测试设备，不访问微信数据"),font=("Microsoft YaHei",14,"bold")).pack(pady=12)
    label=tk.Label(root,justify="left",wraplength=455,text="仅在本机输入 Muse Gadget SDK Token。请勿发给聊天助手。\n请用可信网络，保存工作，准备好触控板。蓝牙将暂时断开。\n手机打开 Muse 的添加设备页。输完请稍等驱动切换提示。",font=("Microsoft YaHei",10))
    label.pack(padx=20,pady=6)
    entry=tk.Entry(root,show="*",width=48,exportselection=False)
    entry.pack(padx=20,pady=12)
    def clear_input(event=None):
        entry.delete(0,tk.END)
        entry.focus_set()
        return "break"
    def select_all(event):
        entry.select_range(0,tk.END)
        entry.icursor(tk.END)
        return "break"
    entry.bind("<Control-a>",select_all)
    entry.bind("<Control-A>",select_all)
    entry.bind("<Control-BackSpace>",clear_input)
    clear_button=tk.Button(root,text="清空输入，重新填写",command=clear_input)
    clear_button.pack(pady=4)
    entry.focus_force()
    status=queue.Queue()
    abort=threading.Event()
    state={"running":False}
    def worker(token):
        ok=False
        try:
            READY.touch(exist_ok=False)
            end=time.monotonic()+360
            while time.monotonic()<end and not abort.wait(.45) and not CANCEL.exists():
                if binding()=="winusb":
                    mark("configured")
                    status.put("正在等待 Windows 启动临时驱动。无需重启。")
                    until=time.monotonic()+43
                    while time.monotonic()<until and not abort.wait(1) and not CANCEL.exists():
                        if binding()!="winusb" or not started():
                            continue
                        time.sleep(2)
                        if binding()=="winusb" and started() and not abort.is_set() and not CANCEL.exists():
                            mark("started")
                            ok=advertise(kit,token,status,abort,destination=destination)
                            break
                    break
        except Exception as exc:
            # Only local, fixed stage labels. Never serialize exception text.
            kind=type(exc).__name__
            mark(kind if kind in {"TransportInitError","USBErrorAccess","USBErrorBusy",
                "USBErrorNotFound","USBErrorNoDevice","TimeoutError","ModuleNotFoundError",
                "AttributeError","ValueError","USBErrorNotSupported","OSError"} else "failed")
        finally:
            DONE.touch(exist_ok=True)
            status.put(ok)
    def start():
        token=entry.get().strip()
        if not kit.config._SDK_TOKEN.fullmatch(token):
            label.configure(text="令牌格式不符。请从 gadgets.muse.ai 完整复制，在此重新输入。")
            return
        state["running"]=True
        clear_button.destroy()
        entry.destroy()
        button.destroy()
        label.configure(text="已就绪，正在等待临时驱动。\n有系统授权提示时，请核对来源后确认。请保留此窗口。")
        threading.Thread(target=worker,args=(token,),daemon=True).start()
    button=tk.Button(root,text="准备独立配对",command=start)
    button.pack(pady=14)
    def update():
        while not status.empty():
            event=status.get()
            if type(event) is bool:
                state["running"]=False
                label.configure(text=("设备已配对，凭据已加密。" if event else "配对未确认。")+
                    "\n正在结束配对流程。请按配对说明恢复并核验蓝牙驱动。")
                root.after(10000, root.destroy)
                return
            label.configure(text=event)
        root.after(300,update)
    def cancel():
        if state["running"]:
            abort.set()
            CANCEL.touch(exist_ok=True)
            label.configure(text="正在取消，结束后请核验蓝牙恢复。")
        else:
            root.destroy()
    root.protocol("WM_DELETE_WINDOW",cancel)
    root.after(300000,lambda:None if state["running"] else cancel())
    update()
    root.mainloop()


if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Pairing unavailable. No session details logged.")
        sys.exit(2)
