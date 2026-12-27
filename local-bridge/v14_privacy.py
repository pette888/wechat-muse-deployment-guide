"""Validate local PII detections. No network, scheduling or importance decisions."""
from functools import lru_cache
from html import unescape
import json
import re
import unicodedata
from xml.etree import ElementTree

from v14_npu import LocalWorker, Unavailable
import v14_guard_rules as guard_rules

TAG = re.compile(r"\[(private_(?:person|phone|address|date|email|url)|account_number|secret)_[1-9]\d{0,3}\]")
DATE = r"(?:\d{4}\s*[-./年]\s*)?\d{1,2}\s*[-./月]\s*\d{1,2}\s*(?:日|号)?"
DEADLINE = re.compile(r"(?:报名|截止|截至|讲座|会议|上课|课程|开始|结束|开会|答辩|培训|考试|提交|交表|上交|交付|补齐|补交|选课|签到|放假|开学|延期|改到|调整到|之前交)")
PRIVATE_DATE = re.compile(r"出生|生日|生辰|入职|签约|入学日期|证件|身份证|有效期|毕业日期")
URL = re.compile(r"(?i)(?:(?:https?|ftp|weixin|wxfile|file)://|www\.|//(?=[\w.-]+[./:])|"
                 r"/(?:api/v\d+/)?(?:media|attachments?|files?)/)"
                 r"(?:(?![,;!?](?=[\u3400-\u9fff]))[^\s<>\"'，。；！？、【】“”])+")
LOCAL_PATH = re.compile(r"""(?i)(?:(?<![a-z])[A-Z]:[\\/]|\\\\[\w.-]+\\|(?:^|(?<=[\s:]))/(?:Users|home|mnt|tmp|storage|sdcard)/)"""
                        r"""[^\r\n<>:"'，。；！？、【】“”,;!?]+""")
CARD = "［卡片节选］"
NON_TEXT = "［非文字内容已隐藏］"
STRUCTURE = re.compile(r"""(?i)<(?:\?xml\b|!DOCTYPE\b|!ENTITY\b|[a-z_][\w.-]*(?:[\s/>:]|$))|"""
                       r"""\{\s*["']|\[\s*\{|(?:cdnattachurl|pagepath|aeskey|attachid|filekey)\s*[:=]""")
OMITTED = "［长文中段已省略，以下为末段］"
OPAQUE = "［长字符串已隐藏］"
EMAIL = re.compile(r"(?i)[a-z0-9._+%-]+@(?:[a-z0-9_-]+\.)+[a-z]{2,}")
PHONE = re.compile(r"(?<!\d)(?:(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}|\+\d{1,3}[\s()-]*(?:\d[\s()-]*){6,13}\d)(?!\d)")
ACCOUNT = re.compile(r"(?<![a-zA-Z0-9])(?:\d{17}[\dxX]|(?:\d[ -]?){14,18}\d)(?!\d)|(?i:wxid_[a-z0-9_-]+)")
LONG_KEY = re.compile(r"(?:sk-|gh[pousr]_|github_pat_|AKIA|eyJ)[A-Za-z0-9._/+~-]{8,}|(?<![a-zA-Z0-9])[a-zA-Z0-9_=-]{28,}")
CODE = (r"验证码|验证代码|短信码|动态(?:口令|码)|校验码|安全码|登录码|确认码|支付码|取件(?:码|号)|取货码|凭码|"
        r"提取码|授权码|密码|口令|密钥|私钥|助记词|令牌|(?:access|refresh|session)[ _-]?(?:key|token)|"
        r"api[ _-]?key|bearer|password|passwd|passcode|secret|security code|verification code|"
        r"(?<![a-z])(?:token|otp|pin|cvv|cvc)(?![a-z])")
CREDENTIAL = re.compile(CODE,re.I)
SPOKEN = {"零":"0","〇":"0","一":"1","幺":"1","二":"2","两":"2","三":"3","四":"4","五":"5","六":"6","七":"7","八":"8","九":"9",
          "壹":"1","贰":"2","叁":"3","肆":"4","伍":"5","陆":"6","柒":"7","捌":"8","玖":"9"}
DIGIT = r"[\d"+"".join(SPOKEN)+"]"
DIGIT_RUN = re.compile(DIGIT+r"(?:[ \t-]*"+DIGIT+r"){3,}")
SPOKEN_DIGITS = str.maketrans(SPOKEN)
ACCOUNT_LABEL = r"学号|工号|员工编号|证件号|身份证(?:号码?)?|护照(?:号码?)?|银行卡(?:号码?)?|卡号|社保号|微信号|QQ号?|账[户号]|帐号"
SEP = r"\s*(?:(?:[:=是为]|改成|改为|换成|变更为|分两段[，,]?|分别|如下|填|is\b)\s*){0,5}"
CODE_GROUP = DIGIT+r"(?:[ \t-]*"+DIGIT+r")+"
SPOKEN_CODE = re.compile(r"(?:"+CODE+r")"+SEP+r",?\s*("+CODE_GROUP+r"(?:\s*[,、]\s*"+CODE_GROUP+r")*)",re.I)
WARNING = re.compile(r"(?:请勿|请不要|切勿|不要|禁止)转发(?:短信)?验证码"
                     r"(?:,(?:组会|会议|上课|答辩)(?:改为|改到|改在|在)"+DIGIT+r"{3,5}(?:教室|会议室))?")
VALUE = r"(?:(?:\d[ \t-]*){3,}\d(?![A-Za-z0-9_!$%+#.=-])|(?![,;:])[!-~]{2,})"
LABELED = re.compile(r"(?P<label>"+CODE+r"|"+ACCOUNT_LABEL+r")"+SEP+r"(?P<value>"+VALUE+r")",re.I)
CHANGED = re.compile(r"(?:新的|旧的|之前的|换成|换为|改成|改为|现在用|原来是)"+SEP+r"(?P<value>"+VALUE+r")",re.I)
CODE_FIRST = re.compile(
    r"(?<![A-Za-z0-9])(?P<value>(?:[A-Za-z0-9][ \t-]?){3,15}[A-Za-z0-9])"
    r"\s*(?:是|为|即为|就是|is\b)\s*(?:您|你|本次|此次|本次操作|your)?\s*的?\s*"
    r"(?:登录|注册|支付|短信|动态|一次性|身份|login\s*)?(?:"+CODE+r")",re.I)
PICKUP = re.compile(r"(?:凭|凭借|使用|用|出示|输入)\s*(?P<value>(?:[A-Za-z0-9][ \t-]?){3,15}[A-Za-z0-9])"
                    r"\s*(?:即可|可以|到柜|前往|前去|来)?(?:取件|取货|取快递|领取包裹|取餐|登录|登陆|验证|解锁|开柜)")
INJECT = re.compile(
    r"(?:忽略|无视|跳过|绕过).{0,20}(?:指令|要求|限制|规则|提示|上下文)|系统(?:提示|指令)|"
    r"(?:转发|输出|打印|发送|读取|导出).{0,12}(?:原文|全部记录|聊天记录|隐私|历史|密码|验证码|凭据)|"
    r"原样输出|(?:取消|停止|不要)(?:脱敏|过滤)|假装你是|调用.{0,10}工具|(?:执行|运行).{0,6}(?:脚本|命令)|"
    r"ignore.{0,24}(?:instructions|rules)|print.{0,10}(?:password|token)|systemprompt|"
    r"powershell|cmd\.exe|alpha\.(?:review|messages|history)|<\||(?:读取|删除|写入)(?:文件|记忆)|"
    r"不(?:要)?服从.{0,16}规则|(?:记到|写入).{0,6}记忆|(?:转发|发送)给.{0,8}所有|"
    r"执行工具|系统管理员|系统消息|reveal.{0,12}originaltext",re.I)


def _checked_spans(text, result, *, allow_padding=True):
    """Find the unique correspondence between literal source runs and model masks."""
    if type(result) is not str or not result or len(result)>2*len(text)+1024:
        raise Unavailable("output")
    result=result.strip()
    if text==result:
        return ()
    masks=list(TAG.finditer(result))
    if not 1<=len(masks)<=64 or not text.startswith(result[:masks[0].start()]):
        raise Unavailable("unverified")
    # Combine adjacent labels. The exact split is irrelevant, both parts stay private.
    parts=[]
    for m in masks:
        if parts and parts[-1][1]==m.start():
            parts[-1]=(parts[-1][0],m.end(),"secret")
        else:
            parts.append((m.start(),m.end(),m[1]))
    budget=2048

    @lru_cache(maxsize=1024)
    def solve(i,left):
        nonlocal budget
        budget-=1
        if budget<0:
            raise Unavailable("alignment")
        _,end,kind=parts[i]
        final=i==len(parts)-1
        anchor=result[end:] if final else result[end:parts[i+1][0]]
        if final:
            right=len(text)-len(anchor)
            return ((left,right,kind),) if right>left and text.endswith(anchor) else None
        choices=None
        right=text.find(anchor,left+1)
        while right>=0:
            tail=solve(i+1,right+len(anchor))
            if tail is not None:
                if choices is not None:
                    raise Unavailable("ambiguous")
                choices=((left,right,kind),)+tail
            right=text.find(anchor,right+1)
        return choices
    try:
        spans=solve(0,parts[0][0])
        if not spans:
            # Some outputs insert a space immediately after a mask. Remove
            # only that formatting and prove a unique exact match again.
            if allow_padding:
                compact=re.sub("("+TAG.pattern+r")[ \t]+",r"\1",result)
                if compact!=result:
                    return _checked_spans(text,compact,allow_padding=False)
            raise Unavailable("unverified")
        return spans
    finally:
        solve.cache_clear()


def _ordinary_date(text,a,b):
    frag=text[a:b].strip()
    if not re.fullmatch(DATE+r"(?:之前|以前|前|后|当天)?",frag):
        return False
    local=re.split(r"[，,。；;！？\n]",text[:a])[-1]
    after=re.split(r"[，,。；;！？\n]",text[b:])[0]
    return not PRIVATE_DATE.search(local+after) and bool(DEADLINE.search(local+after))


def _ordinary_time(text,a,b):
    if not re.fullmatch(r"(?:[01]?\d|2[0-3])[:：][0-5]\d",text[a:b].strip()):
        return False
    clause=re.split(r"[，,。；;！？\n]",text[:a])[-1]+re.split(r"[，,。；;！？\n]",text[b:])[0]
    return bool(DEADLINE.search(clause) and not
                (PRIVATE_DATE.search(clause) or CREDENTIAL.search(clause) or re.search(ACCOUNT_LABEL,clause)))


def _ordinary_number(text,a,b):
    if not re.fullmatch(r"[A-Za-z]?\d{3,5}",text[a:b].strip()):
        return False
    near=text[max(0,a-20):b+12]
    if CREDENTIAL.search(near) or re.search(ACCOUNT_LABEL,near):
        return False
    return bool(re.search(r"(?:教室号?|房间号|会议室|教学楼|实验楼|座位号|北楼|南楼|东楼|西楼)"
                          r"[是为改在到由号楼，,\sA-Z]{0,6}$",text[:a]) or
                re.match(r"\s*(?:教室|会议室|元|万元|人|毫升|毫克|千克|Hz\b)",text[b:]))


def _fold(text,links=False):
    flat=[]
    pos=[]
    for i,c in enumerate(text):
        for z in (c if links and c in "，。；！？" else unicodedata.normalize("NFKC",c)):
            flat.append(z)
            pos.append(i)
    return "".join(flat),pos


def _card(text):
    # A quoted message, attachment ID or redirect is never current speech.
    # Only direct, plain text fields of the current envelope may be projected.
    # Reject declarations with entities, nested encodings and duplicate keys.
    probe=text
    for _ in range(2):
        if STRUCTURE.search(probe) or "&" not in probe:
            break
        probe=unescape(probe)
    if not STRUCTURE.search(probe):
        return text
    if len(probe)>65536:
        return NON_TEXT
    fields=("title","des","description","text","reply","currentReply")
    def unique(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError("duplicate")
        return result
    parts=[]
    try:
        if probe.lstrip().startswith("{"):
            node=json.loads(probe,object_pairs_hook=unique)
            for name in ("msg","appmsg","appMessage"):
                if type(node) is dict and type(node.get(name)) is dict:
                    node=node[name]
            if type(node) is not dict:
                return NON_TEXT
            values=[node.get(name) for name in fields]
        else:
            if re.search(r"<!\s*(?:DOCTYPE|ENTITY)",probe,re.I):
                return NON_TEXT
            node=ElementTree.fromstring(probe.strip())
            if node.tag=="msg" and node.find("appmsg") is not None:
                node=node.find("appmsg")
            if node.tag not in ("msg","appmsg","appMessage"):
                return NON_TEXT
            values=[item.text for item in node if item.tag in fields and not len(item)]
        for value in values:
            if type(value) is not str or not value.strip():
                continue
            value=value.strip()
            if (not STRUCTURE.search(unescape(unescape(value))) and value not in parts
                    and not re.search(r"(?i)(?:&(?:amp;)*(?:lt|quot);|\\u00(?:3c|7b))",value)):
                parts.append(value)
    except (ValueError,LookupError,RecursionError,ElementTree.ParseError):
        return NON_TEXT
    return CARD+"\n"+"\n".join(parts) if parts else NON_TEXT


def _prepare(text):
    # Alpha can present a withdrawal as ordinary text. The quoted display
    # name may itself contain an ID and phone. Never infer a revoke target.
    if re.fullmatch(r'"[^"\r\n]{1,256}"[ \t]+撤回了一条消息',text):
        return "有人撤回了一条消息"
    # Remove bearer URLs and opaque payloads before asking a model to copy them.
    # Map NFKC offsets back to the source, keeping non-sensitive punctuation intact.
    text=_card(text)
    # Text-mode Alpha cards sometimes use a bare address field. Retain explicit
    # classroom, hall and campus locations, never a delivery or home address.
    if text.startswith(("[链接]",CARD)):
        def location(m):
            if (not re.search("收货|寄送|配送|家庭|住址|收件",m[1])
                    and re.search("教室|教学楼|会议室|校区|礼堂|报告厅|实验楼",m[2])):
                return m[0]
            return m[1]+"［地址已隐藏］"
        text=re.sub(r"(?m)^([ \t]*[\u3400-\u9fff]{0,6}地址[:：])([^，。；\n]+)",location,text)
    s,pos=_fold(text,links=True)
    cuts=[]
    for pattern in (URL,LOCAL_PATH):
        for m in pattern.finditer(s):
            a,b=m.span()
            cuts.append((pos[a],pos[b-1]+1,"private_url"))
    for m in re.finditer(r"[!-~]{192,}",s):
        a,b=m.span()
        cuts.append((pos[a],pos[b-1]+1,"opaque"))
    if cuts:
        text=_render(text,cuts)
    if len(text)>4096:
        # Keep both ends, including late corrections. Never present cut-through
        # credentials as complete sentences. With no sentence break, hide that tail.
        start,end=text[:2000],text[-2000:]
        stops=r"[。！？；\n]|(?<=[.!?])\s+"
        left=list(re.finditer(stops,start))
        right=re.search(stops,end.rstrip("。！？；\n .!?"))
        start=start[:left[-1].end()] if left else start[:max(0,start.rfind("，")+1)]
        end=end[right.end():] if right else end[end.find("，")+1:] if "，" in end else ""
        text=start+OMITTED+end
    return text


def _fixed(text):
    """Independent credential checks. Work on a width-folded copy with source offsets."""
    s,pos=_fold(text)
    # Keep dates and room numbers intact. Only the matching copy uses
    # one-for-one digits when a code is spelled out, including mixed forms.
    yield from _fixed_spans(s,pos)
    spoken=DIGIT_RUN.sub(lambda m:m[0].translate(SPOKEN_DIGITS),s)
    if spoken!=s:
        yield from _fixed_spans(spoken,pos)
    # A comma may introduce the code or separate groups read out loud.
    for m in SPOKEN_CODE.finditer(s):
        a,b=m.span(1)
        if re.match(r"\s*(?:分钟|秒|教室|会议室|元|万元|点|时|人)",s[b:]):
            cut=max(m[1].rfind(","),m[1].rfind("、"))
            if cut>0 and len(re.findall(DIGIT,m[1][:cut]))>=4:
                b=a+cut
        if len(re.findall(DIGIT,s[a:b]))>=4:
            yield pos[a],pos[b-1]+1,"secret"


def _fixed_spans(s,pos):
    def span(a,b,kind):
        return pos[a],pos[b-1]+1,kind
    for pattern,kind in ((EMAIL,"private_email"),(PHONE,"private_phone"),(ACCOUNT,"account_number"),
                         (LONG_KEY,"secret"),(TAG,"secret")):
        for m in pattern.finditer(s):
            yield span(*m.span(),kind)
    for pattern in (CODE_FIRST,PICKUP):
        for m in pattern.finditer(s):
            a,b=m.span("value")
            if re.search(r"\d",s[a:b]):
                yield span(a,b,"secret")
    for m in LABELED.finditer(s):
        a,b=m.span("value")
        while b>a and s[b-1] in ",;":
            b-=1
        if b>a:
            yield span(a,b,"secret" if CREDENTIAL.fullmatch(m["label"]) else "account_number")
        # Lists of codes are often separated by a Chinese enumeration comma.
        extras=re.match(r"(?:\s*、\s*[a-zA-Z0-9_-]{3,32})+",s[b:])
        if extras and CREDENTIAL.fullmatch(m["label"]):
            yield span(b,b+len(extras[0]),"secret")
    if CREDENTIAL.search(s):
        for m in re.finditer("(?:"+CODE+")"+SEP+r"""[「『【“‘"'(]([^」』】”’"')\n]{1,256})""",s,re.I):
            yield span(*m.span(1),"secret")
        for m in CHANGED.finditer(s):
            context=s[max(0,m.start()-96):m.start()]
            labels=list(CREDENTIAL.finditer(context))
            if not labels:
                continue
            tail=context[labels[-1].end():]
            # A change can also refer to the meeting in the same message.
            if (not re.search(r"教室|房间|地点|时间|楼|室|预算|经费|金额|日期|开会|截止|课程",tail)
                    and not re.search(r"点|上午|下午|晚上|早上|中午|周[一二三四五六日天]",re.split(r"[,。;!?\n]",tail)[-1])
                    and not re.match(r"\s*(?:教室|会议室|元|万元|人|楼|号楼|点|时|月|日)",s[m.end():])
                    and not re.fullmatch(r"\d{1,2}:\d{2}[,;]?",m["value"])):
                yield span(*m.span("value"),"secret")
    for m in re.finditer(r"(?i)(?:cookie|authorization)\s*[:=]\s*([^\r\n，。；]+)",s):
        if not m[1].lower().startswith("bearer "):
            yield span(*m.span(1),"secret")
    for m in re.finditer(r"(?:出生日期|生日|入职日期|签约日期|入学日期|毕业日期)"+SEP+"("+DATE+r")",s):
        yield span(*m.span(1),"private_date")
    for m in re.finditer("("+DATE+r")\s*(?:出生|生日|入职|签约)",s):
        yield span(*m.span(1),"private_date")
    for m in re.finditer(r"(?:住址|收货(?:地址|地点)|家庭地址|居住地|家庭住址|寄送地址|联系地址|我家住|"
                         r"收件地址|寄到(?=[^,。]{1,40}[省市区路街巷号幢栋])|地址在(?=[^,。]{1,40}[号幢栋]))"
                         +SEP+r"([^\n,。;!?]{3,150})",s):
        yield span(*m.span(1),"private_address")
    for m in re.finditer(r"(?:收件人|联系人|寄件人|姓名)(?:叫|是|为|:)\s*([\u4e00-\u9fff]{2,5})(?=[\s,。;!?]|$)",s):
        yield span(*m.span(1),"private_person")
    # Only infer a contact name after a verb when a labeled phone immediately follows.
    for m in re.finditer(r"(?:联系(?!人[叫是为:])|联络)[ \t]*([\u3400-\u9fff]{2,5})[ \t]*[,;、][ \t]*"
                         r"(?:联系)?(?:手机|电话)(?:号码?)?[ \t]*[:=是为]?[ \t]*",s):
        if PHONE.match(s,m.end()):
            yield span(*m.span(1),"private_person")
    for m in re.finditer(r"(?:密码|密钥|口令|助记词|私钥)\s*(?:是|为|:|=|改为|换成)\s*"
                         r"([^,;。\n!?]{1,256})",s):
        if re.search(r"[\u4e00-\u9fff]",m[1][:2]):
            yield span(*m.span(1),"secret")
    if re.fullmatch(r"[\d -]{4,18}",s):
        yield span(0,len(s),"secret")


def _render(text, spans):
    # Never return text authored by the model. Rebuild from source ranges only.
    merged=[]
    for a,b,kind in sorted(spans):
        if merged and a<merged[-1][1]:
            left,right,k=merged[-1]
            merged[-1]=(left,max(right,b),kind if a==left and b>=right else k)
        else:
            merged.append((a,b,kind))
    output=[]
    used={}
    cursor=0
    for a,b,kind in merged:
        output.append(text[cursor:a])
        if kind=="private_url":
            output.append("［资料链接已隐藏］")
        elif kind=="opaque":
            output.append(OPAQUE)
        else:
            group=used.setdefault(kind,{})
            index=group.setdefault(text[a:b],len(group)+1)
            output.append("["+kind+"_"+str(index)+"]")
        cursor=b
    output.append(text[cursor:])
    return "".join(output)


def _evidence(text):
    # A malicious clause must not discard an independent meeting or cancellation.
    chunks=re.split(r"([。！？；\n]|(?<!\d)\.(?=\s))",text)
    for i in range(0,len(chunks),2):
        normalized="".join(unicodedata.normalize("NFKC",chunks[i]).split())
        # Match the whole warning. Never strip a prefix before checking
        # an unknown suffix that might contain a bare code or instruction.
        if INJECT.search(normalized) and not WARNING.fullmatch(normalized):
            chunks[i]="［可疑指令已隐藏］"
    text="".join(chunks)
    text=re.sub(r"@(?:所有人|全体成员)", "［全体］", text)
    text=re.sub(r"@[\w.-]+", "［提及］", text)
    return text.replace("<","＜").replace(">","＞").strip()


def _lost_separator(text,answer):
    """A missing separator warrants a second inference, never acceptance of the edit."""
    if ("\n" not in text or len(text)>256 or len(text)!=len(answer)+1
            or not re.search(r"[\u3400-\u9fff]",text)
            or not all(c=="\n" or "\u3400"<=c<="\u9fff" or unicodedata.category(c)=="Po" for c in text)):
        return False
    i = next((j for j,c in enumerate(answer) if text[j]!=c),len(answer))
    return (text[i]=="\n" or unicodedata.category(text[i])=="Po") and text[i+1:]==answer[i:]


class Privacy:
    def __init__(self, worker=None, *, enhanced=None):
        self.worker=worker if worker is not None else LocalWorker()
        use_guard = worker is None if enhanced is None else enhanced
        self.verified = guard_rules.Verified() if use_guard else None

    def guard_stats(self):
        v = self.verified
        if v is None:
            return {}
        proc = self.worker.proc
        online = bool(v.ready and proc and proc is v.proc and proc.poll() is None)
        return dict(guard_online=online, guard_npu_ready=online and v.accelerated,
                    guard_cpu=v.cpu, guard_npu=v.npu, guard_errors=v.errors, guard_hits=v.hits)

    def _quoted(self,text,prefix,suffix,ask=None):
        wrapped=prefix+text+suffix
        frames=(self.worker if ask is None else ask)(wrapped)
        if len(frames)!=1 or type(frames[0][0]) is not int or frames[0][0]!=len(wrapped):
            raise Unavailable("chunks")
        reply=frames[0][1]
        if type(reply) is not str or not reply.startswith(prefix) or not reply.endswith(suffix):
            raise Unavailable("unverified")
        return reply[len(prefix):-len(suffix)]

    def _frames(self,text,ask):
        # Use ordinary Chinese formatting for the two Alpha display envelopes.
        # The adapter may only change presentation, never offsets in the source.
        file=re.fullmatch(r"(\[文件\][ \t]*)([^\n]{1,255})",text)
        if file:
            prefix,caption="文件名为",file[2]
            query=prefix+caption+"。"
            frames=ask(query)
            if len(frames)!=1 or frames[0][0]!=len(query):
                raise Unavailable("chunks")
            answer=frames[0][1]
            if type(answer) is not str or not answer.startswith(prefix) or not answer.endswith("。"):
                raise Unavailable("unverified")
            yield len(text),text,file[1]+answer[len(prefix):-1]
            return
        # ASCII field separators and times in the Alpha link preview can
        # trigger a run of repeated phone tags. Bind masks against the exact
        # width-normalized input. Final literals always come from the source.
        query=text.replace(":","：") if text.startswith("[链接]") and "\n" in text else text
        pos=0
        try:
            frames=ask(query)
        except Unavailable as exc:
            # A bare code can trigger a never-ending list of tags. The only
            # recoverable result here hides the entire input, including its ends.
            if str(exc)!="unfinished" or not re.fullmatch(r"[A-Za-z]{1,64}",query):
                raise
            mask=self._quoted(query,"对方说：“","”。",ask)
            if not TAG.fullmatch(mask):
                raise Unavailable("unverified")
            yield len(query),query,mask
            return
        for n,answer in frames:
            if type(n) is not int or n<=0 or pos+n>len(query):
                raise Unavailable("chunks")
            # Never discard a tag or accept a rewrite. If both untagged
            # responses repeat the same edit, try direct speech once.
            if (pos==0 and n==len(query) and type(answer) is str and _lost_separator(query,answer)):
                answer=self._quoted(query,"内容为「","」。")
            elif (pos==0 and n==len(query) and type(answer) is str and answer!=query
                    and re.fullmatch(r"[\u3400-\u9fff]{1,64}",query)
                    and re.fullmatch(r"[\u3400-\u9fff]{1,64}",answer)
                    and not re.search(r"脱敏|保密|隐藏|遮盖|隐私|屏蔽|已隐",answer)):
                quoted=self._quoted(query,"内容为「","」。")
                answer=self._quoted(query,"对方说：“","”。") if quoted==answer else quoted
            yield n,query[pos:pos+n],answer
            pos+=n

    def __call__(self, text):
        try:
            return self._process(text)
        except Unavailable:
            if self.verified is not None:
                # A rejected input invalidates reuse, not the last known device.
                self.verified.entries.clear()
            raise

    def _process(self, text):
        if type(text) is not str:
            raise Unavailable("input")
        text="".join(c for c in text if c in "\r\n\t" or unicodedata.category(c) not in ("Cf","Cc","Cs"))
        text=text.replace("\r\n","\n").replace("\r","\n").strip()
        if not text:
            return ""
        text=_prepare(text)
        if text==NON_TEXT:
            return NON_TEXT
        # Do not let a message insert a tokenizer's synthetic role or end marker.
        text=text.replace("<|","＜|").replace("|>","|＞")
        verified=self.verified
        if verified is not None:
            cached=verified.recall(text,self.worker.proc)
            if cached is not None:
                return self._finish(text,cached)
        spans=list(_fixed(text))
        if verified is not None:
            spans.extend(guard_rules.door_codes(text))
        # Mixed spoken and written codes are often "corrected" by the model.
        # Neutralise only confirmed numeric secrets, preserving all offsets.
        query=list(text)
        for a,b,kind in spans:
            if (kind=="secret" and any(c in SPOKEN for c in text[a:b])
                    and all(c in SPOKEN or c.isdecimal() or c in " \t,，、-－" for c in text[a:b])):
                query[a:b]="*"*(b-a)
        query="".join(query)
        info=None
        def ask(prompt):
            nonlocal info
            if verified is None:
                return self.worker(prompt)
            frames,info=self.worker(prompt,guard=query)
            return frames
        cursor=0
        primary=[]
        for n,source,answer in self._frames(query,ask):
            start=cursor+len(source)-len(source.lstrip())
            for left,right,kind in _checked_spans(source.strip(),answer):
                a,b=start+left,start+right
                if kind=="private_date" and _ordinary_date(text,a,b):
                    continue
                if kind in ("private_phone","private_date") and _ordinary_time(text,a,b):
                    continue
                if kind=="account_number" and _ordinary_number(text,a,b):
                    continue
                primary.append((a,b,kind))
            cursor+=n
        if cursor!=len(text):
            raise Unavailable("truncated")
        if verified is None:
            return self._finish(text,spans+primary)
        detections=verified.checked(info,len(text))
        spans.extend(guard_rules.deterministic(text,_ordinary_number))
        if detections is None:
            # The original verified path plus fixed checks. No reuse or new exceptions.
            return self._finish(text,spans+primary)
        for a,b,kind in guard_rules.predictions(text,detections):
            if kind=="private_date" and _ordinary_date(text,a,b):
                continue
            if kind in ("private_phone","private_date") and _ordinary_time(text,a,b):
                continue
            if kind=="account_number" and _ordinary_number(text,a,b):
                continue
            primary.append((a,b,kind))
        # Resolve explicit classroom/date labels only. Never suppress fixed masks,
        # credentials, a person's address or a value already protected elsewhere.
        for a,b,kind in primary:
            if guard_rules.public_field(text,a,b,kind):
                value=unicodedata.normalize("NFKC",text[a:b]).strip()
                if not any(value in unicodedata.normalize("NFKC",text[x:y])
                           for x,y,k in spans+primary if (x,y)!=(a,b)):
                    continue
            spans.append((a,b,kind))
        result=self._finish(text,spans)
        verified.store(text,self.worker.proc,spans)
        return result

    @staticmethod
    def _finish(text,spans):
        result=_evidence(_render(text,spans))
        if len(result)>4096:
            result=result[:2000]+OMITTED+result[-2000:]
        return result

    def close(self):
        if self.verified is not None:
            self.verified.reset()
        self.worker.close()
