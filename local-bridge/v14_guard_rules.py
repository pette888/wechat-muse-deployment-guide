"""Local policy for Guard. Only character positions and verified labels are reusable."""
from collections import OrderedDict
import hmac
import ipaddress
import re
import secrets
import time

from v14_guard import KIND

PRIVATE=re.compile(r'生日|生辰|出生|生于|证件|护照|身份证|入职|入学日期|签约|毕业日期|就诊|预约|旅行|有效期|签发|驾照|病历|birthday|birth date|date of birth|\bdob\b|passport',re.I)
HOME=re.compile(r'我家|家里|住[址在处家]?|搬家|寝室|宿舍|公寓|小区|单元|收件|收货|寄到|邮寄|送货|快递|address|apt\b|street|lane\b',re.I)
PUBLIC=re.compile(r'上课|教室|教学楼|实验楼|会议室|机房|开会|组会|例会|班会|考试|答辩|讲座|校庆|课程|培训|提交|交稿|截止|通知|开学|放假|投票|班车|比赛|作业|签到|延期|meeting|class\b|lecture|submit',re.I)
RULES=[
 ('secret',re.compile(r'(?:密码|口令|密钥|暗号|解锁|通行码|门禁码|提取码|开机码)(?:就|先|临时)?(?:叫做?|用|设成|是|为|改为|换成|[:：=])\s*[「“‘【『"]?([^，。,！!？?；;、\s」”’】』"]{2,64})')),
 ('private_date',re.compile(r'(?:出生|生日|生辰|护照|有效期|证件|身份证|\bDOB\b)[^\n,，。；;]{0,10}?((?:[0-9０-９〇零一二三四五六七八九]{4}\s*[.年/-]\s*)?[0-9０-９一二三四五六七八九十]{1,3}\s*[.月/-]\s*[0-9０-９一二三四五六七八九十]{1,3}日?)',re.I)),
 ('secret',re.compile(r'(?:开门|解锁|进门|开柜|取件|开锁|门禁|登录|登陆|登进|验证|校验|支付|动态码|短信|开机|口令|密码)[^\n，,。；;]{0,10}?([零〇幺一二两三四五六七八九壹贰叁肆伍陆柒捌玖\d](?:[ \t\-－]?[零〇幺一二两三四五六七八九壹贰叁肆伍陆柒捌玖\d]){3,17}+)(?!\s*(?:分钟|秒|万元|元|人|毫升|教室|会议室|年))')),
 ('account_number',re.compile(r'(?i)(?:微信(?:号)?|会员(?:编号|号)|用户(?:名|账号)|账号|帐户|学号|ID\b)(?:是|为|叫|[:：=])?\s*([a-z0-9][a-z0-9_-]{4,50})')),
]
IP=re.compile(r'(?<![a-zA-Z0-9:.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\d.])|(?<![\w:])(?:[A-Fa-f0-9]{0,4}:){2,7}[\da-fA-F]{0,4}(?![a-zA-Z0-9:])')
def extra(s):
    for k,rule in RULES:
        for m in rule.finditer(s):yield (*m.span(1),k)
    for m in IP.finditer(s):
        try:ipaddress.ip_address(m[0])
        except ValueError:continue
        yield (*m.span(),'secret')
SPOKEN=re.compile(r'[\d零〇幺一二两三四五六七八九壹贰叁肆伍陆柒捌玖](?:[ \t\-－]?[\d零〇幺一二两三四五六七八九壹贰叁肆伍陆柒捌玖]){3,17}')
ACCESS=re.compile(r'门(?:禁|锁|口|码|按)|进门|开门|校门|按键|门卫|刷卡|开柜|解锁|通行|登入|登录|登进|凭证|校验|验证码|动态码|取件|取货|位数|开锁|进楼|PIN\b|OTP\b',re.I)
DORM=re.compile(r'(?:[一二三四五六七八九十\d]{1,3}号?(?:楼|舍|栋|幢|单元)|宿舍|公寓|小区|寝室|门牌|号院)')
PACK=re.compile(r'(?:压缩包|附件|压缩文件|加密包|文档)(?:要|请|需)?(?:用|输入|填入)\s*[「“‘【『"]?([^\s，。,；;」”’】』"]{3,64}?)(?:[」”’】』"])?(?:来)?(?:打[开開]|解压|解密|解锁)')
SERVICE=re.compile(r'(?:场馆|图书馆|体育馆|自习区|阅览室|食堂|班车|车次|前台|窗口|检修|开放|清场|场地|场次|球馆)')
CLOCK=re.compile(r'(?:[上本下这]?周[一二三四五六日天]?|[今明后]天?|早上?|上午|下午|中午|晚上?|傍晚|凌晨|午间|夜间|清晨|早晨|晚间|周末|[零一二两三四五六七八九十\d]{1,3}点半?|\d{1,2}[:：]\d{2})+(?:前|后)?')
NICK=re.compile(r'(?:请|找|托|问|叫|联系|通知|麻烦|喊|让|拉|把|转告|告诉|邀请|拜托|交给|发给|安排|转给|替|给|由|跟|和|提醒|帮|约|邀|等|带上|陪)\s*'
                r'([小老][赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛'
                r'范彭鲁韦马苗方俞任袁柳鲍史唐费薛雷贺倪汤殷罗郝安常傅顾孟黄穆萧尹姚邵汪毛戴宋熊纪舒董梁杜'
                r'阮蓝闵林徐高夏蔡田胡樊霍万卢莫石崔龚邓于丁曾程余刘肖易龙叶白钟赖贾邱江廖郭谭齐陆祁侯段邢'
                r'曲闫邸欧黎康毕兰邝童景庞凌包池卓温洪文边蒲辛耿伍翟晏成宁缪盛屈付郁祝虞商郜桑柴阎庄隋瞿梅'
                r'乔路颜巫芦应左聂])'
                r'(?=(?:[本上下这]?周|星期|礼拜)[一二三四五六日天]|今[早晚天]|明[天早晚]|后天|上午|下午|晚上|早上|一起|拉|加|进|入|发|来|去|说|看|读|回|一|帮|通|转|办|聊|带|补|讲|交|拿|到|的|在|和|也|参|负|做|[，。；\s]|$)')
CIPHER=re.compile(r'(?:压缩包|加密包|文件|附件|安装包|文档|表格|资料包|PDF|ZIP)(?:要|请|需)?(?:用|输入|填入)\s*'
                  r'(?:[「“‘【『"]([^「“‘【『」”’】』"\n]{2,80})[」”’】』"]|([a-z0-9_+!@$#.%\-]{4,60}))'
                  r'\s*(?:来|就能|可以)?(?:解压|解密|解锁|开锁|打开)',re.I)
DOOR=re.compile(r'(?:门(?:禁|锁|口)?|入户|道闸|柜|开锁|解锁|进楼)[^，。！？；;\n]{0,7}(?:按|输|填|键入|输入|敲)\s*$')
TAIL=re.compile(r'^\s*(?:就|便|即|才|然后|即可|直接|就能|就可以)?(?:能|可以)?(?:打开|开|进入|解锁|通行|验证|取件|进|放行|确认)|^\s*(?:[。！；，,;]|$)')
def specific(text):
    for m in NICK.finditer(text):yield (*m.span(1),'private_person')
    for m in CIPHER.finditer(text):
        j=1 if m[1] else 2
        if j==1 or any(c.isdigit() or c in '_!@$#+%' for c in m[j]):
            yield (*m.span(j),'secret')


def door_codes(text):
    for m in SPOKEN.finditer(text):
        if DOOR.search(text[max(0,m.start()-20):m.start()]) and TAIL.search(text[m.end():m.end()+14]):
            yield (*m.span(),'secret')
PUBLIC_CLASS=re.compile(r'开课|结课|上课|授课|辅导课|排课|停课|复课|补课|课表|调课|校历|选课|校庆')
PUBLIC_DATE=re.compile(r'(?:\d{4}\s*[-./年]\s*)?\d{1,2}\s*[-./月]\s*\d{1,2}\s*[日号]?')
LOCKER=re.compile(r'(?:[东西南北]门)?(?:智能|快递|取件|自提)柜')


def deterministic(s, ordinary_number):
    yield from specific(s)
    yield from extra(s)
    for m in PACK.finditer(s):
        yield (*m.span(1),'secret')
    for m in SPOKEN.finditer(s):
        part=re.split(r'[。！？；\n]',s[:m.start()])[-1][-14:]
        tail=re.split(r'[。！？；\n]',s[m.end():])[0][:14]
        if (ACCESS.search(part+tail) and
            not re.match(r'\s*(?:秒|分钟|元|万元|教室|会议室|毫升|人|年|月|日|点|毫克|千克|小时)',tail)
            and not ordinary_number(s,*m.span())
            and not re.search(r'(?:教室|楼|预算|座位号|会议室|经费|房间|室号|报销)(?:在|改为|是|为|[:：])?\s*$',part)):
            yield (*m.span(),'secret')


BREAK = re.compile(r'[，,。！？；;\n]|(?<=[.!?])\s+')
DATE_CUE = re.compile(r'(?:开课|结课|上课|授课|补课|调课|固件|发布|构建|编译)(?:时间|日期)?'
                      r'(?:是|为|在|改为|改到|[:：])?\s*$|\bsubmit(?:ted)?\s+(?:on|by)\s*$',re.I)
ROOM_CUE = re.compile(r'(?:教室|会议室)(?:号)?(?:是|为|在|改为|改到|[:：])?\s*$')
ROOM = re.compile(r'(?:[东西南北]楼|教学楼|实验楼|[一二三四五六七八九]教)[ \t]*[A-Za-z]?\d{3,5}(?:教室|会议室)?')
ROOM_USE = re.compile(r'训练|培训|授课|开课|上课|讲座|地点|会议|考试|组会|讨论|答辩')
FACILITY_BOOKING = re.compile(r'(?:场馆|球馆|阅览室|图书馆|座位|自习区)(?:的)?预约|预约[^，,。！？；;\n]{0,10}(?:场馆|球馆|阅览室|图书馆|座位|自习区)')
SENSITIVE = re.compile(r'电话|手机|联系号码|口令|密码|验证码|提取码|门禁|取件码|账号|学号|证件|工号|令牌|登录|密钥|护照|银行卡|生日|出生|住址|宿舍|我家|家庭|单元|小区')


def context(s,a,b):
    return BREAK.split(s[:a])[-1],BREAK.split(s[b:],maxsplit=1)[0]


def public_field(s,a,b,kind):
    """Only an exact class number or dated event with a direct label is eligible."""
    if kind not in ("private_date","private_phone","account_number"):
        return False
    before,after = context(s,a,b)
    value = s[a:b].strip()
    if PRIVATE.search(before+after) or SENSITIVE.search(before+after):
        return False
    if kind=="private_date":
        return bool(PUBLIC_DATE.fullmatch(value) and DATE_CUE.search(before))
    return bool(re.fullmatch(r'[0-9０-９]{3,4}',value) and ROOM_CUE.search(before)
                and re.fullmatch(r'\s*(?:教室|会议室)?\s*',after))


def validate(info, length):
    if (type(info) is not dict or type(info.get("ready")) is not bool or
            info.get("device") not in ("cpu","npu") or
            (info["device"]=="npu" and not info["ready"]) or
            type(info.get("spans")) is not list or len(info["spans"])>128):
        raise ValueError("guard reply")
    for row in info["spans"]:
        if type(row) not in (list,tuple) or len(row)!=4:
            raise ValueError("guard shape")
        a,b,kind,p = row
        if (type(a) is not int or type(b) is not int or not 0<=a<b<=length or
                type(kind) is not str or kind not in KIND.values() or
                type(p) is not float or not 0<=p<=1):
            raise ValueError("guard range")
    return info["spans"]


def predictions(s, detections):
    for a,b,kind,p in detections:
        before,after = context(s,a,b)
        word = s[a:b]
        part = before+word+after
        if kind=="private_address":
            if any(m.start()<=a and b<=m.end() for m in LOCKER.finditer(s)):
                continue
            if (not HOME.search(part) and not SENSITIVE.search(part) and
                    ROOM.fullmatch(word) and ROOM_USE.search(before+after)):
                continue
            home = HOME.search(part) or (DORM.search(word) and HOME.search(s))
            if not home and PUBLIC.search(part) and re.search(
                    r'教学楼|教室|会场|会议室|实验楼|机房|报告厅',word):
                continue
            cutoff = .5 if home else .98
        elif kind=="private_date":
            # A seat/venue reservation can contain a relative weekday or a deadline.
            # Keep personal appointments and absolute dates subject to the normal checks.
            if (CLOCK.fullmatch(word) and FACILITY_BOOKING.search(part)
                    and not PRIVATE.search(part.replace("预约","")) and not SENSITIVE.search(part)):
                continue
            private = PRIVATE.search(part)
            if not private and (PUBLIC.search(part) or PUBLIC_CLASS.search(part) or
                                SERVICE.search(s) and CLOCK.fullmatch(word)):
                continue
            cutoff = .5 if private else .98
        else:
            cutoff = .8
        if p>=cutoff:
            yield a,b,kind


class Verified:
    """One grant, one pipeline, one worker. No message text or global cache."""
    def __init__(self):
        self.reset()
        self.hits = self.cpu = self.npu = self.errors = 0
        self.ready = self.accelerated = False

    def reset(self):
        self.entries = OrderedDict()
        self.salt = secrets.token_bytes(32)
        self.proc = None

    def key(self,s):
        return hmac.digest(self.salt,s.encode("utf8"),"sha256")

    def recall(self, s, proc):
        if proc is None or proc is not self.proc or proc.poll() is not None:
            if self.proc is not None:
                self.reset()
            return None
        key = self.key(s)
        if key not in self.entries:
            return None
        expires,spans = self.entries[key]
        if time.monotonic()>=expires:
            del self.entries[key]
            return None
        self.entries.move_to_end(key)
        self.hits += 1
        return spans

    def checked(self, info, length):
        try:
            ds = validate(info,length)
        except ValueError:
            self.reset()
            self.ready = self.accelerated = False
            self.errors += 1
            return None
        if self.accelerated!=info["ready"]:
            self.reset()
        self.ready = True
        self.accelerated = info["ready"]
        if info["device"]=="cpu":
            self.cpu += 1
        else:
            self.npu += 1
        return ds

    def store(self, s, proc, spans):
        if proc is not self.proc:
            self.reset()
            self.proc = proc
        if proc is None or proc.poll() is not None or not self.ready or len(spans)>128:
            return
        self.entries[self.key(s)] = (time.monotonic()+600,tuple(spans))
        if len(self.entries)>128:
            self.entries.popitem(last=False)
