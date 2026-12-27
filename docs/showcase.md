# When a meeting changes, Muse sends the new plan to WeChat

*Community project · Muse Gadget SDK · Windows + Linux · Local privacy filtering*

I built a personal assistant that follows updates in WeChat conversations I authorize. A dedicated Muse side chat reviews the context. A second side chat delivers short reminders through my own ClawBot.

Imagine a group posts “9 am, room 1203, door code …” and follows up with “10 am, room 1302 instead.” I want the updated time and room in one reminder. The access code should stay on my PC.

![Message processing and delivery](v14-flow.svg)

- **On Windows**, Alpha supplies authorized messages. An Intel NPU runs a small Qwen privacy model locally. Software checks the proposed edits against the source and holds uncertain results for review. Filtered excerpts and necessary context go to Muse in the cloud.
- **In Muse**, a dedicated analysis session decides what needs attention. A separate delivery session keeps analysis out of ordinary replies.
- **On Linux**, a persistent bridge connects that delivery session to one person's WeChat. The fallback task checks for missed handoffs. A daily digest can include items already delivered.

One naturally occurring reminder reached desktop WeChat about 28 seconds after the source message. The next fallback check did not claim it again. In 244 fictional privacy cases, all 206 labeled sensitive strings were absent from the final output, while 543 of 545 retention targets remained. These observations are limited to the measured cases.

[Project and installation](https://github.com/pette888/wechat-muse-deployment-guide) · [Testing and limitations](verification.md) · [Synthetic corpus](../data/privacy-synthetic.jsonl)

## 中文简介

群里先发了开会通知，接着改了时间和教室。希望微信里收到的是最后确认的安排，门禁口令留在电脑上。这个项目用 Alpha 读取本人授权的消息，用本机 NPU 做隐私处理，再让 Muse 判断哪些事值得提醒。收发和分析各用一个会话，十分钟补查只看未交接事项，晚间日报把当天仍有效的安排放在一起。

示例为虚构内容。项目由社区独立开发，与上游产品没有官方合作或背书关系。
