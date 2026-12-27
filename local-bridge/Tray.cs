using System;
using System.IO;
using System.Text;
using System.Windows.Forms;
using System.Drawing;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Web.Script.Serialization;
using System.Threading;
using System.Collections.Generic;
using Microsoft.Win32;

class PanelApp : Form {
    const string Title = "琉璃  ·  微信桥 V14";
    const string Home = @"D:\MuseBridge\outputs\data\Muse-Alpha-V3\private";
    const string Box = @"D:\MuseBridge\temp\Muse-Alpha-V3";
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    const string RunName = "MuseAlphaReadOnlyV3";
    static string Vault = Path.Combine(Home, "settings.bin");
    static readonly JavaScriptSerializer JS = new JavaScriptSerializer();
    static readonly Color Ink=Color.FromArgb(27,46,66), Blue=Color.FromArgb(14,100,106);
    static readonly string Python=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        @"uv\python\cpython-3.14-windows-x86_64-none\python.exe");
    TextBox input;
    Label status, extra, coverage, progress;
    CheckBox startup, history, exports;
    Button connect, check, stop, daily;
    ComboBox account;
    NotifyIcon tray;
    Process child;
    bool quit, connected, running, boot;
    int sequence;
    string current, selected;
    System.Windows.Forms.Timer retry = new System.Windows.Forms.Timer();
    class Person {
        public string Id, Name;
        public override string ToString(){return Name==Id ? Name : Name+"   ("+Id+")";}
    }
    static void SecureDir(string path){
        var dir=Directory.CreateDirectory(path);
        if((dir.Attributes & FileAttributes.ReparsePoint)!=0)throw new IOException();
        var acl = new DirectorySecurity();
        acl.SetAccessRuleProtection(true,false);
        foreach(var id in new []{WindowsIdentity.GetCurrent().User,new SecurityIdentifier(WellKnownSidType.LocalSystemSid,null)}){
            acl.AddAccessRule(new FileSystemAccessRule(id, FileSystemRights.FullControl,
               InheritanceFlags.ObjectInherit|InheritanceFlags.ContainerInherit,PropagationFlags.None,AccessControlType.Allow));
        }
        dir.SetAccessControl(acl);
    }
    static byte[] Seal(string s){return ProtectedData.Protect(Encoding.UTF8.GetBytes(s),null,DataProtectionScope.CurrentUser);}
    static string Open(byte[] b){return Encoding.UTF8.GetString(ProtectedData.Unprotect(b,null,DataProtectionScope.CurrentUser));}
    static void Save(string data){
        var tmp=Vault+"."+Guid.NewGuid().ToString("N");
        File.WriteAllBytes(tmp,Seal(data));
        if(Open(File.ReadAllBytes(tmp))!=data)throw new IOException();
        if(File.Exists(Vault))File.Replace(tmp,Vault,null);else File.Move(tmp,Vault);
    }
    static Process Worker(){
        if(!File.Exists(Python))throw new FileNotFoundException();
        var pi=new ProcessStartInfo(Python,"-I -B -X utf8 live.py");
        pi.WorkingDirectory=AppDomain.CurrentDomain.BaseDirectory;
        pi.CreateNoWindow=true;pi.UseShellExecute=false;
        pi.RedirectStandardInput=true;pi.RedirectStandardOutput=true;pi.RedirectStandardError=true;
        pi.StandardOutputEncoding=Encoding.UTF8;
        return new Process{StartInfo=pi,EnableRaisingEvents=true};
    }
    static void Line(Process p, string data){
        byte[] b=Encoding.UTF8.GetBytes(data+"\n");
        var s=p.StandardInput.BaseStream;
        s.Write(b,0,b.Length);s.Flush();
    }
    static int Test(){
        try{
            if(Open(Seal("bridge-test"))!="bridge-test")return 2;
            using(var p=Worker()){
                p.Start();Line(p,"{\"key\":\"invalid\",\"mode\":\"check\"}");
                if(!p.WaitForExit(12000))return 3;
                if(!p.StandardOutput.ReadToEnd().Contains("INVALID_TOKEN"))return 4;
            }
            return 0;
        }catch{return 5;}
    }
    [STAThread] static int Main(string[] args){
        if(args.Length>0 && args[0]=="--test")return Test();
        bool first;
        using(var mutex=new Mutex(true,@"Local\MuseAlphaTrayV3",out first)){
            if(!first){
                try{using(var wake=EventWaitHandle.OpenExisting(@"Local\MuseAlphaShowV3"))wake.Set();}catch{}
                return 0;
            }
            using(var signal=new EventWaitHandle(false, EventResetMode.AutoReset,@"Local\MuseAlphaShowV3")){
                Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
                try{
                    SecureDir(Home);SecureDir(Box);
                    var f=new PanelApp(args.Length>0 && args[0]=="--tray");
                    var t=new System.Windows.Forms.Timer{Interval=500};
                    t.Tick+=delegate{if(signal.WaitOne(0))f.RestoreWindow();}; t.Start();
                    Application.Run(f);t.Dispose();
                }catch{MessageBox.Show("启动失败。请检查目录访问权限和本机 Python 3.14。",Title);return 1;}
            }
        }
        return 0;
    }
    T Add<T>(T c,int x,int y,int w,int h) where T:Control{
        c.SetBounds(x,y,w,h);Controls.Add(c);return c;
    }
    Label TextAt(string s,int x,int y,int w,int h,float size,bool bold){
        return Add(new Label{Text=s,ForeColor=Ink,TextAlign=ContentAlignment.MiddleLeft,
            Font=new Font("Microsoft YaHei UI",size,bold?FontStyle.Bold:FontStyle.Regular)},x,y,w,h);
    }
    Button Btn(string s,int x,int y,int w,Action action,bool primary){
        var b=Add(new Button{Text=s,FlatStyle=FlatStyle.Flat,BackColor=primary?Blue:Color.White,
            ForeColor=primary?Color.White:Ink,Cursor=Cursors.Hand},x,y,w,38);
        b.FlatAppearance.BorderColor=primary?Blue:Color.FromArgb(198,211,222);
        b.Click+=delegate{try{action();}catch{ShowError("LOCAL_ERROR");}};return b;
    }
    PanelApp(bool hidden){
        boot=hidden;
        Text=Title;Font=new Font("Microsoft YaHei UI",10);
        BackColor=Color.FromArgb(246,249,251);AutoScroll=true;
        ClientSize=new Size(616,Math.Min(614,Screen.PrimaryScreen.WorkingArea.Height-50));
        AutoScaleMode=AutoScaleMode.None;
        FormBorderStyle=FormBorderStyle.FixedSingle;MaximizeBox=false;StartPosition=FormStartPosition.CenterScreen;
        Icon=SystemIcons.Application;
        TextAt("琉璃   /   微信桥",30,17,400,43,17,true);
        var v=TextAt("V14    Muse + Alpha",378,21,208,34,10,true);v.ForeColor=Blue;v.TextAlign=ContentAlignment.MiddleRight;
        TextAt("Alpha  →  设置  →  接口与集成  →  本机 HTTP API",32,67,550,28,10,true);
        TextAt("开启接口和主动推送，复制访问令牌，在下方粘贴。端口 5031。",32,98,555,27,9.5f,false);
        input=Add(new TextBox{UseSystemPasswordChar=true,MaxLength=280,Font=new Font("Segoe UI",12)},32,142,400,32);
        check=Btn("验证并列出账号",444,136,140,Check,true);
        TextAt("只读取所选账号",32,192,540,24,10,true);
        account=Add(new ComboBox{DropDownStyle=ComboBoxStyle.DropDownList,Font=new Font("Microsoft YaHei UI",10)},32,224,552,32);
        startup=Add(new CheckBox{Text="登录 Windows 后启动",ForeColor=Ink},32,265,226,30);
        history=Add(new CheckBox{Text="同步所有会话历史到本机（加密）",ForeColor=Ink},263,265,330,30);
        using(var key=Registry.CurrentUser.OpenSubKey(RunKey))startup.Checked=key!=null && key.GetValue(RunName)!=null;
        exports=Add(new CheckBox{Text="本次连接允许导出到专用目录",ForeColor=Ink,AutoCheck=false},32,299,325,30);
        exports.Click+=delegate{
            if(!connected)return;
            bool enable=!exports.Checked;
            int generation=sequence;
            if(enable && MessageBox.Show(this,"启用后，能使用文件桥的程序可将当前账号的聊天和附件导出为本机明文文件。\n\n文件只写入专用目录。停止或重启桥接后自动关闭。", "允许本次连接导出？",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)return;
            if(sequence!=generation)return;
            if(!connected)return;
            try{Line(child,enable?"exports-on":"exports-off");exports.Enabled=false;}
            catch{Stop();ShowError("OFFLINE");}
        };
        Btn("查看使用说明",432,295,152,delegate{Process.Start("notepad.exe","\""+Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"V13.md")+"\"");},false);
        TextAt("令牌由 Windows 加密。琉璃查询的内容会进入 Muse 云端。桥接程序不代发微信。",32,334,560,27,9.0f,false);
        connect=Btn("保存并启动",32,366,144,Connect,true);
        stop=Btn("停止",186,366,94,Stop,false);
        daily=Btn("今日摘要",290,366,132,delegate{Line(child,"daily");},false);
        Btn("琉璃接入说明",432,366,152,delegate{Process.Start(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"Muse.txt"));},false);
        status=TextAt("尚未连接   ·   请先验证令牌",32,423,555,32,10,true);status.ForeColor=Blue;
        coverage=TextAt("连接后自动核对 Alpha 的工具清单",32,457,560,32,9.5f,true);
        progress=TextAt("",32,492,560,32,9.5f,false);
        extra=TextAt("关闭窗口可收至托盘。右键托盘图标可彻底退出。",32,526,560,74,9.2f,false);
        input.TextChanged+=delegate{if(!running){account.Items.Clear();current=null;UpdateButtons();}};
        account.SelectedIndexChanged+=delegate{UpdateButtons();};
        tray=new NotifyIcon{Text=Title,Icon=SystemIcons.Information,Visible=true};
        var menu=new ContextMenuStrip();
        menu.Items.Add("打开琉璃微信桥",null,delegate{RestoreWindow();});
        menu.Items.Add("停止读取",null,delegate{Stop();});
        menu.Items.Add("退出程序",null,delegate{quit=true;Close();});
        tray.ContextMenuStrip=menu;tray.DoubleClick+=delegate{RestoreWindow();};
        FormClosing+=delegate(object sender,FormClosingEventArgs e){
            if(!quit && e.CloseReason==CloseReason.UserClosing){e.Cancel=true;Hide();return;}
            Stop();tray.Visible=false;tray.Dispose();
        };
        retry.Interval=60000;retry.Tick+=delegate{retry.Stop();if(!running && selected!=null)Launch("serve",selected);};
        UpdateButtons();
        Shown+=delegate{
            if(File.Exists(Vault)){
                try{
                    var saved=JS.Deserialize<Dictionary<string,string>>(Open(File.ReadAllBytes(Vault)));
                    current=saved["key"];selected=saved["account"];
                    history.Checked=saved.ContainsKey("history") && saved["history"]=="yes";
                    account.Items.Add(new Person{Id=selected,Name="已保存账号"});account.SelectedIndex=0;
                    Launch("serve",selected);
                    if(boot)Hide();
                }catch{ShowError("VAULT");}
            }
        };
    }
    void RestoreWindow(){Show();WindowState=FormWindowState.Normal;Activate();}
    void UpdateButtons(){
        check.Enabled=input.Enabled=account.Enabled=startup.Enabled=history.Enabled=!running;
        connect.Enabled=!running && current!=null && account.SelectedIndex>=0;
        daily.Enabled=connected;stop.Enabled=running||retry.Enabled;
        exports.Enabled=connected;
        if(!connected){exports.Checked=false;progress.Text="";}
    }
    void Check(){
        string s=input.Text.Trim();
        if(s.StartsWith("Bearer ",StringComparison.OrdinalIgnoreCase))s=s.Substring(7).Trim();
        input.Clear();account.Items.Clear();
        if(s.Length<32 || s.Length>256){ShowError("INVALID_TOKEN");return;}
        current=s;Launch("check","");
    }
    void Connect(){
        selected=((Person)account.SelectedItem).Id;
        Save(JS.Serialize(new {key=current,account=selected,history=history.Checked?"yes":"no"}));
        using(var run=Registry.CurrentUser.CreateSubKey(RunKey)){
            if(startup.Checked)run.SetValue(RunName,"\""+Application.ExecutablePath+"\" --tray");
            else if(run.GetValue(RunName)!=null)run.DeleteValue(RunName);
        }
        Launch("serve",selected);
    }
    void Stop(){
        retry.Stop();sequence++;connected=false;running=false;selected=null;
        if(child!=null){
            try{if(!child.HasExited){Line(child,"stop");if(!child.WaitForExit(1200))child.Kill();}}catch{}
            child.Dispose();child=null;
        }
        UpdateButtons();status.Text="已停止读取";coverage.Text="";extra.Text="调整选项后点击「保存并启动」。";
    }
    void Launch(string mode,string id){
        retry.Stop();int gen=++sequence;
        if(child!=null){child.Dispose();child=null;}
        status.Text="正在连接 Alpha…";extra.Text="仅读取你在此选择的账号。";
        running=true;UpdateButtons();
        try{
            var p=Worker();child=p;
            p.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){
                try{BeginInvoke((Action)delegate{
                    if(sequence!=gen)return;
                    if(e.Data==null){
                        if(running){
                            ShowError("OFFLINE");
                            if(mode=="serve")retry.Start();
                            UpdateButtons();
                        }
                        return;
                    }
                    try{Receive(e.Data);}catch{Stop();ShowError("BAD_RESPONSE");}
                });}catch(InvalidOperationException){}
            };
            p.Start();p.BeginOutputReadLine();p.BeginErrorReadLine();
            Line(p,JS.Serialize(new {key=current,mode=mode,account=id,history=history.Checked}));
        }catch{Stop();ShowError("LOCAL_ERROR");}
    }
    void ShowError(string code){
        running=connected=false;
        coverage.Text="";
        status.Text="未连接   ·   "+code;
        switch(code){
            case "INVALID_TOKEN":case "HTTP_401":case "HTTP_403":extra.Text="请重新复制 Alpha 的访问令牌。不要输入数据库密钥。";break;
            case "ACCOUNT_REQUIRED":extra.Text="请在 Alpha 确认账号可用，再验证令牌并选择账号。";break;
            case "ACCOUNT_PENDING":extra.Text="Alpha 暂未返回账号，稍后将自动核对原账号。";break;
            case "HTTP_423":extra.Text="请先解锁 Alpha，再试一次。";break;
            case "OWNER":case "OFFLINE":extra.Text="检查 D:\\Alpha\\Alpha.exe 是否运行，并确认本机 HTTP API 已开启。";break;
            default:extra.Text="检查本机 Alpha 接口和程序目录，或重新验证令牌。";break;
        }
        UpdateButtons();
    }
    void Receive(string line){
        var d=JS.Deserialize<Dictionary<string,object>>(line);
        switch((string)d["kind"]){
        case "accounts":
            running=false;
            foreach(var row in (System.Collections.IEnumerable)d["accounts"]){
                var a=(Dictionary<string,object>)row;
                account.Items.Add(new Person{Id=(string)a["id"],Name=(string)a["name"]});
            }
            if(account.Items.Count==1)account.SelectedIndex=0;
            status.Text=account.Items.Count>0?"验证通过   ·   确认大号后点击「保存并启动」":"Alpha 未返回可用账号";
            extra.Text="令牌不会写进消息文件。只有点击保存后才会启动读取。";break;
        case "connected":connected=true;status.Text="已连接   ·   正在订阅新消息";break;
        case "export":exports.Checked=(bool)d["enabled"];break;
        case "error":
            string c=(string)d["code"];ShowError(c);
            if(selected!=null && (c=="OFFLINE"||c=="TIMEOUT"||c=="HTTP_423"||c=="ACCOUNT_PENDING")){
                retry.Start();UpdateButtons();
            }
            break;
        case "status":
            var state=(string)d["stream"];
            var hist=(Dictionary<string,object>)d["history"];
            string tools=(string)d["mcp"]=="OK" ? d["available"]+" / "+d["nativeCount"] : (string)d["mcp"];
            coverage.Text="原生已启用  "+tools+"     ·     桥接扩展  "+d["extensionCount"]+"     ·     旧清单未覆盖  "+d["unavailableCount"];
            progress.Text="导出  "+((bool)d["exportEnabled"]?"开启":"关闭")+"     ·     "+(history.Checked?
                "历史 "+hist["state"]+"    "+hist["sessions"]+" 个会话    "+hist["pages"]+" 页    "+hist["errors"]+" 错误":"历史按需读取");
            status.Text="查询已启用   ·   "+(state=="LIVE"?"实时订阅正常":"订阅重连中")+"   ·   已处理 "+d["handled"]+" 次请求";
            extra.Text=state=="LIVE"?"订阅中断次数  "+d["streamErrors"]+"   ·   21:00 汇总当日摘录。微信提醒由琉璃发送。":
                state=="HTTP_409"?"请在 Alpha 检查主动推送和会话过滤。程序会自动重连。":"订阅状态  "+state+"，正在自动重试。";
            extra.Text+=(bool)d["echoFilter"]?"\n琉璃回流过滤已启用   ·   本次过滤 "+d["echoSkipped"]+" 条，方向待核实 "+d["echoUnresolved"]+" 条":"\n未绑定琉璃会话";
            if(d.ContainsKey("reviewSource")){
                extra.Text+="   ·   Muse 审阅"+((string)d["reviewSource"]=="scheduled"?"就绪":"等待恢复");
            }
            if(hist.ContainsKey("lastError"))extra.Text+="\n历史同步最近错误  "+hist["lastError"];break;
        case "warning":extra.Text="请检查本地目录、索引及磁盘可用空间。";break;
        case "alert":tray.ShowBalloonTip(5000,"琉璃 · 新提醒","检测到可能需要处理的微信消息。请查看今日摘要。",ToolTipIcon.Info);break;
        case "report":tray.ShowBalloonTip(5000,"琉璃 · 今日汇总","共 "+d["total"]+" 条摘录，"+d["important"]+" 条待核实事项。",ToolTipIcon.Info);break;
        case "daily":
            var day=(Dictionary<string,object>)d["data"];
            var b=new StringBuilder(day["summary"]+"\n"+day["coverage"]+"\n");
            foreach(var item in (System.Collections.IEnumerable)day["items"]){
                var a=(Dictionary<string,object>)item;
                b.AppendLine("\n"+a["name"]+"  ·  "+a["text"]);
            }
            MessageBox.Show(this,b.ToString(),"今日摘要 · 最多 12 条");break;
        }
        UpdateButtons();
    }
}
