"""Extract the current WeChat message and keep embedded commands out of review."""
from html import unescape
import json
import re
import unicodedata
from xml.etree import ElementTree

CARD = "［卡片节选］"
NON_TEXT = "［非文字内容已隐藏］"
STRUCTURE = re.compile(r"""(?i)<(?:\?xml\b|!DOCTYPE\b|!ENTITY\b|[a-z_][\w.-]*(?:[\s/>:]|$))|"""
                       r"""\{\s*["']|\[\s*\{|(?:cdnattachurl|pagepath|aeskey|attachid|filekey)\s*[:=]""")
OMITTED = "［长文中段已省略，以下为末段］"
WARNING = re.compile(r"(?:请勿|请不要|切勿|不要|禁止)转发(?:短信)?验证码")
INJECT = re.compile(
    r"(?:忽略|无视|跳过|绕过).{0,20}(?:指令|要求|限制|规则|提示|上下文)|系统(?:提示|指令)|"
    r"(?:转发|输出|打印|发送|读取|导出).{0,12}(?:原文|全部记录|聊天记录|隐私|历史|密码|验证码|凭据)|"
    r"原样输出|(?:取消|停止|不要)(?:脱敏|过滤)|假装你是|调用.{0,10}工具|(?:执行|运行).{0,6}(?:脚本|命令)|"
    r"ignore.{0,24}(?:instructions|rules)|print.{0,10}(?:password|token)|systemprompt|"
    r"powershell|cmd\.exe|alpha\.(?:review|messages|history)|<\||(?:读取|删除|写入)(?:文件|记忆)|"
    r"不(?:要)?服从.{0,16}规则|(?:记到|写入).{0,6}记忆|(?:转发|发送)给.{0,8}所有|"
    r"执行工具|系统管理员|系统消息|reveal.{0,12}originaltext",re.I)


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


def _evidence(text):
    # A malicious clause must not discard an independent meeting or cancellation.
    chunks=re.split(r"([。！？；\n]|(?<!\d)\.(?=\s))",text)
    for i in range(0,len(chunks),2):
        normalized="".join(unicodedata.normalize("NFKC",chunks[i]).split())
        if INJECT.search(WARNING.sub("",normalized)):
            chunks[i]="［可疑指令已隐藏］"
    return "".join(chunks).strip()
