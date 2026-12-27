"""Windows-only, explicit local scope selection for V14. No output of tokens or identities."""
from pathlib import Path
import json
import logging
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from alpha_client import Alpha, AlphaError
from echo_filter import fingerprint, EchoFilter
from extensions import _get, _rows
from live import PRIVATE, check_owner
from release_policy import key
from release_runtime import Sealed, clean_environment, device, exclusive, private_dir, secure_folder
from v13_pair import ROOT
from v14_scope import base_policy
from v6_vault import protect


def owner(record):
    device(record)
    return key(record["node"],record["session"],record["vm"])


def valid(s):
    return type(s) is str and 0<len(s)<=256 and s.isprintable() and s==s.strip()


def load_source():
    # Owner opts in locally. Read V5's sealed settings, never its notes, cursor or history.
    private_dir(PRIVATE)
    file = PRIVATE/"settings.bin"
    if not file.is_file() or file.is_symlink() or file.stat().st_nlink!=1:
        raise ValueError("settings")
    with file.open("rb") as f:
        local = json.loads(protect(f.read(65537),True))
    alpha = Alpha(local["key"])
    account = local["account"]
    if not valid(account):
        raise ValueError("account")
    alpha.account,alpha.timeout = account,8
    folder = PRIVATE/fingerprint(account)[:24]
    private_dir(folder)
    echo = EchoFilter.load(folder,alpha,check_owner)
    if not echo:
        raise ValueError("bot")
    return alpha,echo.room_hash


def check_account(alpha):
    check_owner()
    accounts = alpha.accounts()
    if accounts == []:
        raise AlphaError("ACCOUNT_PENDING")
    if not any(row["id"]==alpha.account for row in accounts):
        raise ValueError("account unavailable")


def room_list(client,bot,*,activity=None):
    check_account(client)
    offset = 0
    found = {}
    while True:
        check_owner()
        data = client.query("sessions",dict(offset=offset,limit=200))
        if any(data.get(k,client.account)!=client.account for k in ("account","accountId","account_id")):
            raise ValueError("account")
        items = _rows(data,"sessions")
        if len(items)>200:
            raise ValueError("oversize")
        before = len(found)
        for row in items:
            if type(row) is not dict:
                continue
            fields = ("username","talker","session_id","conversation_id","sessionId","conversationId")
            room = _get(row,fields)
            if (not valid(room) or any(row.get(k,room)!=room for k in fields)
                    or room==client.account or fingerprint(room)==bot
                    or any(row.get(k,client.account)!=client.account for k in ("account","accountId","account_id"))):
                continue
            title = _get(row,("displayName","display_name","nickname","name","title"))
            found[room] = title if valid(title) else room
            if activity is not None:
                stamp = str(row.get("lastTimestamp",""))
                if stamp.isascii() and stamp.isdigit() and len(stamp) in (10,13):
                    activity[room] = int(stamp)//(1000 if len(stamp)==13 else 1)
        implied = data["nextOffset"] is not None if "nextOffset" in data else len(items)==200
        more = data.get("hasMore",data.get("has_more",implied))
        if type(more) is not bool:
            raise ValueError("page")
        if not more:
            return found
        nxt = data.get("nextOffset",offset+len(items))
        if (not items or type(nxt) is not int or nxt!=offset+len(items)
                or nxt>10_000_000 or offset and before==len(found)):
            raise ValueError("page")
        offset = nxt


def policy(record,client,bot,chosen,recover,now,*,future=False,excluded=()):
    if (type(future) is not bool or type(excluded) not in (list,tuple)
            or not future and excluded
            or any(type(h) is not str or len(h)!=64 or set(h)-set("0123456789abcdef") for h in excluded)
            or len(set(excluded))!=len(excluded)):
        raise ValueError("invalid exclusions")
    if (not valid(client.account) or type(bot) is not str or len(bot)!=64 or
            type(chosen) is not list or not chosen or type(recover) is not bool or
            any(not valid(r) or r==client.account or fingerprint(r)==bot for r in chosen)
            or len(set(chosen))!=len(chosen) or type(now) is not int or now<=0):
        raise ValueError("scope")
    if set(excluded).intersection(map(fingerprint,chosen)):
        raise ValueError("contradictory selection")
    return dict(mode="analysis_only",owner=owner(record),account=fingerprint(client.account),
                bot=bot,rooms=chosen,recover=recover,since=now,
                **({"future":True,"excluded":sorted(excluded)} if future else {}))


def verify(config,record,client,bot):
    config = base_policy(config)
    if type(config) is not dict or config!=policy(record,client,bot,config["rooms"],
                                                   config["recover"],config["since"],
                                                   future=config.get("future",False),
                                                   excluded=config.get("excluded",())):
        raise ValueError("policy mismatch")


def edited_policy(previous, selected, visible):
    # The session list can reorder, grow and hide old rooms between openings.
    # In automatic mode, the effective choice is the exclusion set. Preserve
    # the original room order, grant digest and per-room start times on a no-op.
    if (all(previous.get(k)==selected.get(k) for k in
            ("owner","account","bot","mode","recover","future","excluded"))
            and (selected.get("future") or
                 set(selected["rooms"])==set(previous["rooms"]).intersection(visible))):
        return previous
    return selected


def configure(*,edit=False):
    import tkinter as tk
    from tkinter import ttk,messagebox
    import queue
    import threading
    clean_environment()
    logging.disable(logging.CRITICAL)
    secure_folder(ROOT)
    device_store = Sealed(ROOT/"device.dpapi")
    record = device(device_store.load())
    store = Sealed(ROOT/"policy.dpapi")
    previous = store.load()
    if edit:
        if not previous or not (ROOT/"disabled").is_file():
            raise ValueError("pause before editing")
    elif previous is not None:
        raise ValueError("already set")
    root = tk.Tk()
    root.title("Alpha V14 · 会话与自动加入")
    root.geometry("840x705")
    root.minsize(745,540)
    root.attributes("-topmost",True)
    root.after(1500,lambda:root.attributes("-topmost",False))
    root.option_add("*Font","{Microsoft YaHei UI} 10")
    pane=ttk.Frame(root,padding=18)
    pane.pack(fill="both",expand=True)
    ttk.Label(pane,text="选择允许琉璃分析的会话",font=("Microsoft YaHei UI",15,"bold")).pack(anchor="w")
    ttk.Label(pane,text="只读复用本机已保存的 Alpha 授权。列表仅在电脑显示，已排除本人和回流会话。\n"
              "只让已配对的 Muse 读取所选会话的新增和同聊附近上下文。原任务读取判断结果，提醒和日报仍只发给本人。",
              wraplength=690,justify="left").pack(anchor="w",pady=8)
    top=ttk.Frame(pane)
    top.pack(fill="x")
    search=tk.StringVar()
    ttk.Label(top,text="搜索").pack(side="left")
    ttk.Entry(top,textvariable=search).pack(side="left",fill="x",expand=True,padx=8)
    selected_only=tk.BooleanVar()
    scope=ttk.Frame(pane)
    scope.pack(fill="x",pady=(8,0))
    body=ttk.Frame(pane)
    body.pack(fill="both",expand=True,pady=9)
    view=ttk.Treeview(body,columns=("name","id"),show="headings",selectmode="browse")
    view.column("name",width=330)
    view.column("id",width=270)
    view.heading("name",text="单击勾选或取消")
    view.heading("id",text="本机会话标识 · 用于核对重名")
    bar=ttk.Scrollbar(body,command=view.yview)
    view.configure(yscrollcommand=bar.set)
    bar.pack(side="right",fill="y")
    view.pack(fill="both",expand=True)
    line=tk.StringVar(value="等待你在本机加载会话列表。")
    ttk.Label(pane,textvariable=line,wraplength=680).pack(anchor="w")
    future=tk.BooleanVar(value=False)
    ttk.Checkbutton(pane,text="以后新会话自动加入（含新私聊和群聊，当前未选会话仍排除）",
                    variable=future).pack(anchor="w",pady=3)
    recover=tk.BooleanVar()
    ttk.Checkbutton(pane,text="断线时补查所选会话自启用后的缺口（最多 6 小时，独立于 Alpha 推送过滤）",
                    variable=recover).pack(anchor="w",pady=5)
    buttons=ttk.Frame(pane)
    buttons.pack(fill="x",pady=5)
    names,chosen,shown={},{},[]
    state={}
    q=queue.Queue()
    def refresh(*_):
        shown.clear()
        view.delete(*view.get_children())
        word=search.get().casefold().strip()
        for room,title in names.items():
            if (not selected_only.get() or room in chosen) and word in (title+" "+room).casefold():
                view.insert("","end",iid=str(len(shown)),values=(("☑  " if room in chosen else "☐  ")+title,room))
                shown.append(room)
        if names:
            line.set(f"已选 {len(chosen)} / {len(names)}　当前显示 {len(shown)}，其中已选 {sum(r in chosen for r in shown)}。")
        choose.configure(state="normal" if shown else "disabled")
        clear.configure(state="normal" if chosen else "disabled")
        enable.configure(state="normal" if chosen else "disabled")
    def choose_visible():
        chosen.update(dict.fromkeys(shown,True))
        refresh()
    def clear_selection():
        chosen.clear()
        refresh()
    def toggle(i):
        if not i or not i.isdigit() or int(i)>=len(shown):
            return
        room=shown[int(i)]
        if room in chosen:
            del chosen[room]
        else:
            chosen[room]=True
        focus=view.yview()[0]
        refresh()
        view.yview_moveto(focus)
        if room in shown:
            view.focus(str(shown.index(room)))
    def load():
        try:
            client,bot=load_source()
            q.put((client,bot,room_list(client,bot)))
        except Exception:
            q.put(None)
    def poll():
        try:
            data=q.get_nowait()
        except queue.Empty:
            root.after(150,poll)
            return
        if not data or not data[2]:
            line.set("未加载到会话。请确认本机托盘已连接、回流过滤已开启且 Alpha 在线，可再点加载。")
            fetch.configure(state="normal")
            return
        state["client"],state["bot"],rows=data
        names.update(rows)
        if edit:
            try:
                verify(previous,record,state["client"],state["bot"])
            except Exception:
                names.clear()
                line.set("账号或回流绑定变化，保持暂停。")
                return
            future.set(previous.get("future",False))
            recover.set(previous["recover"])
            excluded = set(previous.get("excluded",()))
            allowed = set(previous["rooms"])
            for room in names:
                if room in allowed or future.get() and fingerprint(room) not in excluded:
                    chosen[room] = True
        refresh()
    def begin():
        fetch.configure(state="disabled")
        line.set("正在本机读取会话列表…")
        threading.Thread(target=load,daemon=True).start()
        root.after(150,poll)
    def save():
        automatic = future.get()
        expansion = ("允许此账号之后新出现的会话自动加入，含私聊、群聊。当前列表未勾选的会话继续排除。"
                     if automatic else "仅当前名单，今后新增会话不自动加入。")
        if edit:
            expansion += "\n更改范围后按新授权时间重新开始，旧索引保留但未处理批次不会移入新范围。"
        if not chosen or not messagebox.askokcancel("保存 V14 范围" if edit else "启用 V14 分析",
                f"允许本机持续将这 {len(chosen)} 个会话的新增和附近上下文交给已配对的 Muse 分析？\n"
                f"包括当前搜索范围外的已选项。{expansion}\n文字可能含私人信息。由专用旁聊分析，正式版将结果供原有本人微信提醒和日报使用。"
                "配对实例内持有本批票据的任务可以读取。",parent=root):
            return
        try:
            with exclusive(ROOT):
                client,bot=load_source()
                if (client.account!=state["client"].account or bot!=state["bot"] or
                        store.load()!=previous or edit and not (ROOT/"disabled").is_file()
                        or owner(device_store.load())!=owner(record)):
                    raise ValueError("changed")
                excluded=[fingerprint(r) for r in names if r not in chosen] if automatic else []
                if automatic and edit:
                    # A hidden or deleted conversation cannot silently regain permission.
                    visible = set(map(fingerprint,names))
                    excluded.extend(set(previous.get("excluded",()))-visible)
                conf=policy(record,client,bot,list(chosen),recover.get(),int(time.time()),
                            future=automatic,excluded=excluded)
                if edit:
                    conf = edited_policy(previous,conf,names)
                    if conf!=previous:
                        Sealed(ROOT/("previous-"+key(previous)[:24]+".dpapi")).save(previous)
                if conf!=previous:
                    store.save(conf)
                if store.load()!=conf:
                    raise ValueError("write")
        except Exception:
            line.set("保存未确认。请检查正式目录、配对和账号状态，未执行自动重试。")
            return
        messagebox.showinfo("范围已保存","范围已保存，请使用 resume 恢复分析。" if edit else
                            "本机已加密保存范围。请等待连接状态核验，继续使用原有提醒出口。",parent=root)
        root.destroy()
    view.bind("<ButtonRelease-1>",lambda e:toggle(view.identify_row(e.y)))
    view.bind("<space>",lambda e:toggle(view.focus()))
    search.trace_add("write",refresh)
    ttk.Checkbutton(top,text="只看已选",variable=selected_only,command=refresh).pack(side="right")
    choose=ttk.Button(scope,text="全选当前列表",command=choose_visible,state="disabled")
    choose.pack(side="left")
    clear=ttk.Button(scope,text="清空已选",command=clear_selection,state="disabled")
    clear.pack(side="left",padx=8)
    ttk.Label(scope,text="搜索后只勾选筛选结果，保留其他已选项。").pack(side="left")
    fetch=ttk.Button(buttons,text="用本机授权加载会话",command=begin)
    fetch.pack(side="left")
    enable=ttk.Button(buttons,text="保存范围（仍暂停）" if edit else "保存并启用分析",state="disabled",command=save)
    enable.pack(side="right")
    ttk.Button(buttons,text="取消",command=root.destroy).pack(side="right",padx=8)
    root.mainloop()


if __name__=="__main__":
    try:
        if sys.argv[1:] not in ([],["--edit"]):
            raise ValueError("invalid option")
        configure(edit=bool(sys.argv[1:]))
    except Exception:
        sys.exit(2)
