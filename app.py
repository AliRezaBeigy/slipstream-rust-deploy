#!/usr/bin/env python3
import os,re,sqlite3,subprocess,secrets,hmac,time,threading,shlex,pwd,socket,select,socketserver,ipaddress,shutil,concurrent.futures,ssl,json,fcntl,collections,queue,urllib.request,urllib.parse
from functools import wraps
from contextlib import contextmanager
from flask import Flask,request,redirect,session,render_template_string,flash,abort,jsonify,url_for
from markupsafe import escape

APP='/opt/slipstream-panel'; DB=APP+'/tunnels.db'
BIN=os.environ.get('SLIPSTREAM_BIN','/usr/local/bin/slipstream-client')
PMIN=int(os.environ.get('PORT_MIN','10800')); PMAX=int(os.environ.get('PORT_MAX','11999'))
PANEL_HOST=os.environ.get('PANEL_HOST','0.0.0.0'); PANEL_PORT=int(os.environ.get('PANEL_PORT','18080'))
PANEL_BASE_PATH=open('/etc/slipstream-panel/base-path').read().strip().rstrip('/') if os.path.exists('/etc/slipstream-panel/base-path') else ''
if PANEL_BASE_PATH and not re.fullmatch(r'/[A-Za-z0-9_-]{4,64}', PANEL_BASE_PATH): raise RuntimeError('Invalid panel base path')
LOCAL_HOST='127.0.0.1'; CHECK=1; COOLDOWN=300; ERROR_GRACE_SECONDS=30; START_GRACE_SECONDS=30
LOGDIR='/var/log/slipstream-panel'
LOG_OFFSETS={}
SUSPECT_SINCE={}
LB_DEFAULT_PORT=20818
LB_QUARANTINE=300
LB_LOCK=threading.RLock()
LB_SERVER=None
LB_SERVER_PORT=None
LB_QUARANTINED={}
LB_RR_INDEX=0
EXT_VERSION='1.1.0'
ALERT_QUEUE=queue.Queue(maxsize=500)
ALERT_LAST={}
ALERT_MIN_INTERVAL=120
LB_ACTIVE=collections.Counter()
LB_ACTIVE_LOCK=threading.Lock()
PROBE_INTERVAL=int(os.environ.get('PROBE_INTERVAL','20'))
PROBE_TIMEOUT=float(os.environ.get('PROBE_TIMEOUT','6'))
TUNNEL_MUTATION_LOCK=threading.RLock()
DNS_SCAN_LOCK=threading.RLock()
DNS_SCAN_TEST_HOST='www.google.com'
DNS_SCAN_STATE={"running":False,"cancel":False,"domain":"","phase":"idle","workers":1,"ping_total":0,"ping_done":0,"latency_total":0,"latency_done":0,"ping_results":[],"latency_results":[],"started_at":None}
app=Flask(__name__); app.secret_key=open('/etc/slipstream-panel/secret.key').read().strip()
app.config['SESSION_COOKIE_PATH']=(PANEL_BASE_PATH or '/')

class PanelPathMiddleware:
    def __init__(self, wrapped, prefix): self.wrapped,self.prefix=wrapped,prefix
    def __call__(self, environ, start_response):
        if self.prefix:
            path=environ.get('PATH_INFO','')
            if path == self.prefix or path.startswith(self.prefix + '/'):
                environ['SCRIPT_NAME']=environ.get('SCRIPT_NAME','')+self.prefix
                environ['PATH_INFO']=path[len(self.prefix):] or '/'
            else:
                body=b'Not Found'
                start_response('404 Not Found',[('Content-Type','text/plain; charset=utf-8'),('Content-Length',str(len(body)))])
                return [body]
        return self.wrapped(environ,start_response)
app.wsgi_app=PanelPathMiddleware(app.wsgi_app,PANEL_BASE_PATH)

@app.after_request
def apply_panel_base_path(response):
    if PANEL_BASE_PATH:
        location=response.headers.get('Location')
        if location and location.startswith('/') and not location.startswith(PANEL_BASE_PATH+'/'):
            response.headers['Location']=PANEL_BASE_PATH+location
        if response.mimetype=='text/html':
            body=response.get_data()
            body=body.replace(b'="/', ('="'+PANEL_BASE_PATH+'/').encode())
            body=body.replace(b"('/", ("('"+PANEL_BASE_PATH+'/').encode())
            body=body.replace(b"(\"/", ('(\"'+PANEL_BASE_PATH+'/').encode())
            response.set_data(body)
    return response
PASSWORD=open('/etc/slipstream-panel/admin.password').read().strip()
API_TOKEN=os.environ.get('SLIPSTREAM_API_TOKEN','').strip() or PASSWORD

HTML=r'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Slipstream Manager</title><style>
:root{color-scheme:dark;--bg:#080f1e;--surface:#111d31;--surface2:#0c1729;--line:#263b59;--txt:#edf4ff;--muted:#9aacc7;--blue:#438cff;--cyan:#37d6d0;--green:#25c58b;--red:#ff667c;--amber:#ffc45c;--shadow:0 16px 42px rgba(0,0,0,.24)}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 8% 0%,rgba(48,116,210,.18),transparent 34%),radial-gradient(ellipse at 95% 8%,rgba(35,194,185,.10),transparent 30%),linear-gradient(145deg,#080f1e 0%,#0b1527 55%,#101b30 100%);color:var(--txt);font:15px/1.65 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:1380px;margin:0 auto;padding:30px 22px 54px}
.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin:4px 0 22px}
.brand{font-size:26px;font-weight:850;letter-spacing:-.5px;display:flex;align-items:center;gap:11px}
.brand:before{content:"S";display:inline-grid;place-items:center;width:42px;height:42px;border-radius:13px;background:linear-gradient(140deg,#438cff,#27c8c5);box-shadow:0 8px 24px rgba(55,143,255,.3);color:#fff;font-size:23px}
.sub,.muted{color:var(--muted);font-size:13px}
.card{background:linear-gradient(145deg,rgba(19,32,53,.96),rgba(14,25,43,.96));border:1px solid rgba(105,142,190,.18);border-radius:18px;padding:22px;margin:16px 0;box-shadow:var(--shadow)}
.card h3{font-size:17px;margin:0 0 17px;display:flex;align-items:center;gap:9px}
.card h3:before{content:"";width:4px;height:19px;border-radius:4px;background:linear-gradient(var(--cyan),var(--blue))}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:20px 0}
.stat{position:relative;overflow:hidden;background:linear-gradient(145deg,#142640,#101c30);border:1px solid rgba(105,142,190,.2);padding:17px 19px;border-radius:16px;color:var(--muted);font-size:13px}
.stat:after{content:"";position:absolute;width:100px;height:100px;border-radius:50%;left:-34px;bottom:-55px;background:rgba(67,140,255,.08)}
.num{font-size:30px;font-weight:850;color:var(--txt);line-height:1.4;margin-top:5px;font-variant-numeric:tabular-nums}
.formgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px}
label{display:block;color:#b4c4da;font-size:13px;margin-bottom:7px;font-weight:650}
input,textarea{width:100%;background:#091426;color:var(--txt);border:1px solid #2b4263;border-radius:11px;padding:12px 13px;font:inherit;outline:none;transition:border .18s,box-shadow .18s}
input:focus,textarea:focus{border-color:var(--blue);box-shadow:0 0 0 3px rgba(67,140,255,.14)}
textarea{min-height:78px;resize:vertical;direction:ltr;text-align:left;font-family:ui-monospace,Consolas,monospace}
button,.btn{border:1px solid transparent;border-radius:10px;padding:10px 15px;background:linear-gradient(135deg,#438cff,#3475dc);color:white;font-weight:750;cursor:pointer;text-decoration:none;font-size:13px;display:inline-flex;align-items:center;justify-content:center;gap:6px;transition:transform .16s,filter .16s,box-shadow .16s;box-shadow:0 5px 14px rgba(39,111,220,.16)}
button:hover,.btn:hover{filter:brightness(1.12);transform:translateY(-1px);box-shadow:0 8px 18px rgba(39,111,220,.24)}
button.gray{background:#263b58;border-color:#3a5274;box-shadow:none}
button.green{background:linear-gradient(135deg,#1b9c72,#147d62);box-shadow:0 5px 14px rgba(20,125,98,.16)}
button.danger{background:#592b3a;border-color:#804052;box-shadow:none}
.actions{display:flex;gap:7px;flex-wrap:wrap;align-items:center}
table{width:100%;border-collapse:separate;border-spacing:0;min-width:1050px}
th,td{text-align:right;padding:14px 12px;border-bottom:1px solid rgba(105,142,190,.14);font-size:13px;vertical-align:middle}
th{color:#9fb3cf;font-size:12px;font-weight:750;background:#0c192b;position:sticky;top:0}
th:first-child{border-radius:0 10px 0 0}th:last-child{border-radius:10px 0 0 0}
tbody tr{background:rgba(10,21,37,.35);transition:background .15s}
tbody tr:hover{background:rgba(47,91,145,.14)}
tbody tr:last-child td{border-bottom:0}
.tablewrap{overflow:auto;border:1px solid rgba(105,142,190,.16);border-radius:13px}
.flash{padding:12px 15px;background:rgba(45,105,170,.2);border:1px solid rgba(83,151,220,.28);border-radius:11px;margin:8px 0 14px;color:#dcecff}
.login{max-width:430px;margin:12vh auto}
.pill{display:inline-flex;align-items:center;gap:6px;padding:6px 11px;border-radius:30px;font-size:12px;font-weight:800;white-space:nowrap;border:1px solid transparent}
.up{color:#70e5b5;background:rgba(20,135,95,.17);border-color:rgba(37,197,139,.22)}
.down{color:#ff9cab;background:rgba(186,51,75,.17);border-color:rgba(255,102,124,.2)}
.wait{color:#ffd889;background:rgba(172,121,27,.18);border-color:rgba(255,196,92,.2)}
.hint{color:var(--muted);font-size:13px;line-height:1.9;background:rgba(6,16,30,.38);padding:12px 14px;border-radius:10px;border-right:3px solid #3c8de8}
.dnsform{min-width:210px;max-width:280px}
.dnsform textarea{min-height:65px}
.healthdetail{display:block;color:var(--muted);font-size:11px;margin-top:5px;max-width:210px;line-height:1.6}\n.traffic{font-variant-numeric:tabular-nums;white-space:nowrap;line-height:1.8}.traffic strong{color:#eaf3ff}.traffic .speed{color:#7ddbd2;font-size:11px}.trafficform{margin-top:5px}.trafficform button{padding:5px 8px;font-size:11px}
.timer{display:block;color:#ff9cab;font-size:19px;font-weight:850;direction:ltr;font-variant-numeric:tabular-nums;margin-top:4px}
.domain{font-weight:800;color:#eaf3ff;direction:ltr;display:inline-block}
.small{font-size:11px;color:var(--muted)}
code{color:#8dd8ff;background:rgba(40,112,170,.12);padding:2px 5px;border-radius:5px}
a.btn{background:#263b58;border-color:#3a5274;box-shadow:none}
@media(max-width:800px){.wrap{padding:18px 12px 36px}.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.card{padding:16px;margin:12px 0}.brand{font-size:22px}.num{font-size:25px}}
@media(max-width:460px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.stat{padding:13px}.top .actions{width:100%;justify-content:flex-start}}
</style></head><body data-status-url="/api/status"><div class="wrap">{% with ms=get_flashed_messages() %}{% for m in ms %}<div class="flash">{{m}}</div>{% endfor %}{% endwith %}{% if not logged %}<div class="card login"><div class="brand">Slipstream Manager</div><p class="muted">ورود به پنل مدیریت</p><form method="post" action="/login"><input type="hidden" name="csrf" value="{{csrf}}"><label>رمز عبور</label><input type="password" name="password" required autofocus><p><button style="width:100%">ورود</button></p></form></div>{% else %}
<div class="top"><div><div class="brand">Slipstream Manager</div><div class="sub">مدیریت دامنه‌ها، DNS چندگانه و پایش اتصال Slipstream از روی لاگ</div><div class="small" id="live-status">به‌روزرسانی زنده: در حال اتصال...</div></div><div class="actions"><span class="pill">Ubuntu · systemd</span><a class="btn" href="/dns-scan">🔎 اسکن DNS</a><a class="btn" href="/logout">خروج</a></div></div>
<div class="grid"><div class="stat">کل تونل‌ها<div class="num">{{tunnels|length}}</div></div><div class="stat">متصل<div class="num" id="healthy">{{healthy}}</div></div><div class="stat">در انتظار اتصال مجدد<div class="num" id="cooling">{{cooling}}</div></div><div class="stat">محدوده پورت<div class="num">{{pmin}}–{{pmax}}</div></div></div>
<div class="card"><h3>🌐 مدیریت DNS کلی</h3><form method="post" action="/dns/global"><input type="hidden" name="csrf" value="{{csrf}}"><label>DNS Resolverهای عمومی (هر خط یک مورد، فرمت IP:PORT)</label><textarea name="resolvers" required>{{global_resolvers}}</textarea><div class="actions" style="margin-top:12px"><button class="gray" name="mode" value="save">ذخیره به‌عنوان DNS پیش‌فرض</button><button class="green" name="mode" value="apply" onclick="return confirm('DNSهای واردشده روی تمام تونل‌ها اعمال و تونل‌های فعال به‌ترتیب ری‌استارت می‌شوند. ادامه می‌دهید؟')">اعمال روی همه تونل‌ها</button></div></form><div class="hint" style="margin-top:12px">ذخیره پیش‌فرض فقط روی دامنه‌هایی که از این به بعد اضافه می‌کنی اثر دارد. «اعمال روی همه» DNS تمام تونل‌های فعلی را جایگزین می‌کند و تونل‌های فعال را یکی‌یکی ری‌استارت می‌کند. برای تنظیم متفاوت هر تونل، از بخش ویرایش DNS همان ردیف استفاده کن.</div></div>
<div class="card"><h3>＋ افزودن دامنه</h3><form method="post" action="/add"><input type="hidden" name="csrf" value="{{csrf}}"><div class="formgrid"><div><label>دامنه</label><input name="domain" placeholder="t.example.com" required></div><div><label>DNS Resolverها (هر خط یک مورد)</label><textarea name="resolvers" required>{{global_resolvers}}</textarea></div><div><label>پورت محلی (اختیاری)</label><input name="port" type="number" min="{{pmin}}" max="{{pmax}}" placeholder="خودکار"></div><div><label>گواهی PEM (اختیاری)</label><input name="cert" placeholder="/etc/slipstream/cert.pem"></div><div><label>اعتبارنامه SOCKS5 مقصد این تونل</label><input name="upstream_username" placeholder="نام کاربری SOCKS5 خارجی"><input name="upstream_password" type="password" placeholder="رمز SOCKS5 خارجی"></div></div><p><button>افزودن و اجرای تونل</button></p></form><div class="hint">DNSها به شکل گزینه‌های تکرارشونده <code>--resolver</code> اجرا می‌شوند. وضعیت اتصال بر اساس پیام‌های خود Slipstream بررسی می‌شود: «connection ready»، «connection closed» و «client error».</div></div>
<div class="card"><h3>＋ افزودن گروهی دامنه‌ها</h3><form method="post" action="/add/bulk"><input type="hidden" name="csrf" value="{{csrf}}"><div class="formgrid"><div style="grid-column:1/-1"><label>فهرست دامنه‌ها (هر خط یک دامنه)</label><textarea name="domains" rows="7" placeholder="t1.example.com&#10;t2.example.com&#10;t3.example.com" required></textarea></div><div><label>DNS Resolverها (مشترک برای همه، هر خط یک مورد)</label><textarea name="resolvers" required>{{global_resolvers}}</textarea></div><div><label>پورت شروع (اختیاری؛ پورت‌های بعدی به‌ترتیب تخصیص می‌یابند)</label><input name="port" type="number" min="{{pmin}}" max="{{pmax}}" placeholder="تخصیص خودکار"></div><div><label>گواهی PEM مشترک (اختیاری)</label><input name="cert" placeholder="/etc/slipstream/cert.pem"></div><div><label>اعتبارنامه SOCKS5 مقصد برای همه تونل‌های این گروه</label><input name="upstream_username" placeholder="نام کاربری SOCKS5 خارجی مشترک"><input name="upstream_password" type="password" placeholder="رمز SOCKS5 خارجی مشترک"></div></div><p><button class="green">افزودن و اجرای گروهی</button></p></form><div class="hint">حداکثر ۵۰۰ دامنه در هر بار. دامنه‌های نامعتبر، تکراری یا دارای پورت غیرقابل‌استفاده پیش از ثبت بررسی می‌شوند. پورت‌ها برای هر تونل یکتا هستند و سرویس‌ها یکی‌یکی راه‌اندازی می‌شوند.</div></div>
<div class="card"><h3>⚖ لودبالانسر SOCKS5</h3><form method="post" action="/lb/settings"><input type="hidden" name="csrf" value="{{csrf}}"><div class="formgrid"><div><label>پورت خروجی لودبالانسر</label><input name="lb_port" type="number" min="1" max="65535" value="{{lb_port}}" required></div><div><label>وضعیت</label><div class="hint">{% if lb_enabled %}فعال — پورت خروجی در حال سرویس‌دهی است{% else %}غیرفعال{% endif %}</div><label style="margin-top:10px"><input style="width:auto" type="checkbox" name="lb_enabled" value="1" {% if lb_enabled %}checked{% endif %}> فعال‌سازی لودبالانسر</label></div><div><label>نام کاربری SOCKS5 مقصد لودبالانسر</label><input name="lb_upstream_username" value="{{lb_upstream_username}}" placeholder="نام کاربری SOCKS5 خارجی" autocomplete="off"><input name="lb_upstream_password" type="password" placeholder="{% if lb_upstream_password %}برای تغییر رمز وارد کنید{% else %}رمز SOCKS5 خارجی{% endif %}" autocomplete="new-password"></div><div><label>استراتژی توزیع اتصال</label><select name="lb_strategy"><option value="rr" {% if lb_strategy=='rr' %}selected{% endif %}>Round Robin</option><option value="least" {% if lb_strategy=='least' %}selected{% endif %}>Least Connections</option></select></div><div><label>Telegram Bot Token (برای هشدارها)</label><input name="tg_token" type="password" placeholder="{% if tg_token_set %}برای حفظ توکن خالی بگذار{% else %}توکن ربات تلگرام{% endif %}" autocomplete="new-password"></div><div><label>Telegram Chat ID</label><input name="tg_chat" value="{{tg_chat}}" placeholder="شناسه عددی یا chat ID"></div></div><p><button class="green">ذخیره تنظیمات</button></p></form><form method="post" action="/lb/clear-upstream" onsubmit="return confirm('نام کاربری و رمز SOCKS5 مقصد پیش‌فرض لودبالانسر کاملاً حذف شوند؟')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="danger" type="submit">حذف کامل یوزر و پسورد SOCKS5 لودبالانسر</button></form><div class="hint">آدرس ورودی: <code>SERVER_IP:{{lb_port}}</code> — هر اتصال جدید با روش Round Robin به یکی از تونل‌های سالم و فعال متصل می‌شود. اعتبارنامه هر تونل اولویت دارد؛ اگر برای تونل اعتبارنامه‌ای ثبت نشده باشد، از اعتبارنامه پیش‌فرض SOCKS5 مقصد لودبالانسر استفاده می‌شود.</div><div class="small">تونل‌های حاضر در چرخه: {{lb_backends|join(', ') if lb_backends else 'هیچ تونل سالمی موجود نیست'}}</div></div><div class="card"><h3>تونل‌ها</h3><div class="hint">حجم و سرعت بر اساس حسابداری IP اختصاصی systemd برای هر سرویس است. برای تونل‌های فعلی، شمارش پس از راه‌اندازی مجدد همان سرویس آغاز می‌شود؛ این به‌روزرسانی به‌تنهایی تونل‌ها را قطع نمی‌کند. سرعت با نمونه‌گیری هر ۱۰ ثانیه محاسبه می‌شود.</div>{% if tunnels %}<div class="actions" style="justify-content:flex-start;margin:14px 0"><form method="post" action="/action/all/start" onsubmit="return confirm('تمام تونل‌های ثبت‌شده، حتی موارد متوقف‌شده، اجرا شوند؟')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="green">▶ اجرای همه</button></form><form method="post" action="/action/all/stop" onsubmit="return confirm('تمام تونل‌ها متوقف شوند؟ اتصال کاربران همه تونل‌ها قطع خواهد شد.')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="danger">■ توقف همه</button></form><form method="post" action="/action/all/restart" onsubmit="return confirm('تمام تونل‌های فعال ری‌استارت شوند؟ اتصال کاربران این تونل‌ها موقتاً قطع می‌شود.')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="gray">↻ ری‌استارت همه فعال‌ها</button></form></div>{% endif %}{% if tunnels %}<div class="tablewrap"><table><thead><tr><th>دامنه</th><th>DNSها</th><th>پورت محلی</th><th>سلامت</th><th>حجم ترافیک</th><th>ویرایش DNS</th><th>اعتبارنامه SOCKS5 مقصد</th><th>عملیات</th></tr></thead><tbody>{% for t in tunnels %}<tr data-tunnel-id="{{t.id}}"><td><b class="domain">{{t.domain}}</b><div class="small">{{t.service}}</div><div class="small">تعداد خطا: <span id="fails-{{t.id}}">{{t.failure_count or 0}}</span></div></td><td style="white-space:pre-line;direction:ltr;text-align:left">{{t.resolver}}</td><td style="direction:ltr">127.0.0.1:{{t.port}}</td><td><span id="health-{{t.id}}" class="pill health-badge {{'up' if t.health_state=='connected' else ('wait' if t.health_state=='recovering' else 'down')}}">{{'● متصل' if t.health_state=='connected' else ('● در انتظار' if t.health_state in ['cooldown','recovering'] else ('● توقف دستی' if t.health_state=='manual' else '● قطع شده'))}}</span><span class="healthdetail" id="detail-{{t.id}}">{{t.health_text}}</span><span class="timer" id="timer-{{t.id}}"></span><span class="healthdetail" id="error-{{t.id}}">{{t.last_error or ''}}</span></td><td class="traffic"><div>دریافتی: <strong id="rx-{{t.id}}">—</strong></div><div>ارسالی: <strong id="tx-{{t.id}}">—</strong></div><div>مجموع: <strong id="total-{{t.id}}">—</strong></div><div class="speed" id="speed-{{t.id}}">سرعت: —</div><form class="trafficform" method="post" action="/traffic/reset/{{t.id}}" onsubmit="return confirm('آمار حجم این تونل صفر شود؟')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="gray" type="submit">ریست حجم</button></form></td><td><form class="dnsform" method="post" action="/dns/{{t.id}}"><input type="hidden" name="csrf" value="{{csrf}}"><textarea name="resolvers" required>{{t.resolver}}</textarea><button class="gray">ذخیره DNSها</button></form></td><td><form class="dnsform" method="post" action="/upstream-auth/{{t.id}}"><input type="hidden" name="csrf" value="{{csrf}}"><input name="upstream_username" placeholder="نام کاربری SOCKS5 خارجی" value="{{t.upstream_username}}" autocomplete="off"><input name="upstream_password" type="password" placeholder="{% if t.upstream_password %}برای تغییر رمز وارد کنید{% else %}رمز SOCKS5 خارجی{% endif %}" autocomplete="new-password"><button class="gray">ذخیره اعتبارنامه</button></form><form method="post" action="/upstream-auth/{{t.id}}/clear" onsubmit="return confirm('اعتبارنامه SOCKS5 مقصد این تونل کاملاً حذف شود؟')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="danger" type="submit">حذف کامل یوزر و پسورد و غیرفعال‌سازی احراز هویت مقصد</button></form></td><td><div class="actions">{% if t.enabled %}<form method="post" action="/action/{{t.id}}/stop"><input type="hidden" name="csrf" value="{{csrf}}"><button class="gray">توقف دستی</button></form>{% else %}<form method="post" action="/action/{{t.id}}/start"><input type="hidden" name="csrf" value="{{csrf}}"><button class="green">شروع</button></form>{% endif %}<form method="post" action="/action/{{t.id}}/restart"><input type="hidden" name="csrf" value="{{csrf}}"><button class="gray">ری‌استارت</button></form><a class="btn" href="/logs/{{t.id}}">لاگ</a><form method="post" action="/action/{{t.id}}/delete" onsubmit="return confirm('حذف شود؟')"><input type="hidden" name="csrf" value="{{csrf}}"><button class="danger">حذف</button></form></div></td></tr>{% endfor %}</tbody></table></div>{% else %}<p class="muted">هنوز دامنه‌ای ثبت نشده است.</p>{% endif %}</div>
<div class="card"><h3>منطق پایش سلامت</h3><div class="hint">هر ۱ ثانیه لاگ اختصاصی هر سرویس بررسی می‌شود. پیام «connection closed» یا «client error» یک مهلت بازیابی ۳۰ ثانیه‌ای ایجاد می‌کند؛ اگر در این مدت «connection ready» دیده شود، خطا رفع‌شده تلقی می‌شود. در غیر این صورت، یا در صورت خروج پردازش/خطای «address already in use»، همان تونل متوقف و پس از ۵ دقیقه دوباره اجرا می‌شود. این منطق مطابق اسکریپت مدیریت ارسالی شماست و به پاسخ SOCKS5 وابسته نیست.</div></div>
<script>
function clock(s){s=Math.max(0,Math.floor(s));return String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0')}
function bytes(v){if(v===null||v===undefined)return 'غیرفعال';let n=Math.max(0,Number(v));if(n<1024)return n.toFixed(0)+' B';let u=['KB','MB','GB','TB'];n/=1024;let i=0;while(n>=1024&&i<u.length-1){n/=1024;i++}return n.toFixed(2)+' '+u[i]}
function rate(v){return bytes(v)+'/s'}
const statusApiUrl=document.body.dataset.statusUrl;
let liveRefreshBusy=false;
let liveRefreshTimer=null;
function scheduleStatusRefresh(delay=2000){
 if(liveRefreshTimer)clearTimeout(liveRefreshTimer);
 liveRefreshTimer=setTimeout(()=>{
  liveRefreshTimer=null;
  if(!document.hidden)refresh();
 },delay);
}
async function refresh(){
 if(liveRefreshBusy||document.hidden)return;
 liveRefreshBusy=true;
 try{
  const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),8000);let r;try{r=await fetch(statusApiUrl,{method:'GET',cache:'no-store',credentials:'same-origin',headers:{'Accept':'application/json','Cache-Control':'no-cache'},signal:controller.signal})}finally{clearTimeout(timeout)}
  if(!r.ok)throw new Error('HTTP '+r.status);
  const contentType=r.headers.get('content-type')||'';
  if(!contentType.includes('application/json'))throw new Error('API returned non-JSON response (session or route issue)');
  const d=await r.json();
  if(!Array.isArray(d.tunnels))throw new Error('Invalid status response');
  let h=0,c=0;
  for(const t of d.tunnels){
   const row=document.querySelector('tr[data-tunnel-id="'+t.id+'"]');
   const e=row?.querySelector('.health-badge')||document.getElementById('health-'+t.id);
   if(!e)continue;
   const rx=document.getElementById('rx-'+t.id),tx=document.getElementById('tx-'+t.id),tot=document.getElementById('total-'+t.id),sp=document.getElementById('speed-'+t.id);
   if(rx){rx.textContent=t.traffic_ready?bytes(t.rx):'نیازمند فعال‌سازی';tx.textContent=t.traffic_ready?bytes(t.tx):'نیازمند فعال‌سازی';tot.textContent=t.traffic_ready?bytes(t.rx+t.tx):'—';sp.textContent=t.traffic_ready?'سرعت دریافتی '+rate(t.rx_rate)+' · ارسالی '+rate(t.tx_rate):'حسابداری ترافیک هنوز فعال نشده'}
   const tm=document.getElementById('timer-'+t.id),de=document.getElementById('detail-'+t.id),err=document.getElementById('error-'+t.id),fails=document.getElementById('fails-'+t.id);
   const badgeState=!t.active?'down':(t.healthy?'up':(t.state==='recovering'?'wait':'down'));
   e.className='pill health-badge '+badgeState;
   e.textContent=t.status_text|| (t.healthy?'● متصل':'● قطع شده');
   e.title=t.last_error||'';
   if(t.healthy)h++;
   if(t.state==='cooldown')c++;
   if(de)de.textContent=t.status_detail||t.last_error||'';
   if(tm)tm.textContent=t.state==='cooldown'&&t.retry_at?'بازگشت در '+clock(t.retry_at-Date.now()/1000):'';
   if(err)err.textContent=t.last_error||'';
   if(fails)fails.textContent=t.failure_count||0;
  }
  const healthy=document.getElementById('healthy'),cooling=document.getElementById('cooling');
  if(healthy)healthy.textContent=h;
  if(cooling)cooling.textContent=c;
  const live=document.getElementById('live-status');
  if(live){live.textContent='به‌روزرسانی زنده: فعال · '+new Date().toLocaleTimeString();live.style.color='var(--green)'}
 }catch(e){
  console.error('Live health update failed:',e);
  const live=document.getElementById('live-status');
  if(live){live.textContent='خطا در به‌روزرسانی زنده: '+e.message;live.style.color='var(--red)'}
 }finally{
  liveRefreshBusy=false;
  scheduleStatusRefresh(2000);
 }
}
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden)refresh();
});
refresh();
</script>
{% endif %}</div><style>
#languageSwitch{position:fixed;z-index:99999;top:14px;right:16px;border:1px solid #49658a;border-radius:10px;padding:8px 13px;background:#172b46;color:#fff;font-weight:800;cursor:pointer;box-shadow:0 5px 18px #0005}
html[lang="en"] body{direction:ltr;text-align:left}
html[lang="en"] th,html[lang="en"] td{text-align:left}
html[lang="en"] .hint{border-right:0;border-left:3px solid #3c8de8}
html[lang="en"] .domain,html[lang="en"] textarea{direction:ltr}
html[lang="en"] .timer{direction:ltr}
</style>
<script>
(()=> {
 const exact={...{"مرحله اول: Ping DNS":"Stage 1: DNS Ping","مرحله اول: Ping DNSها":"Stage 1: DNS Ping","DNSهای نهایی سالم (تست کامل Google موفق)":"Healthy DNS results (Google test passed)","Ping ناموفق":"Ping failed","Ping موفق":"Ping successful","Google HTTPS موفق":"Google HTTPS successful","Google HTTPS ناموفق":"Google HTTPS failed","تونل‌های حاضر در چرخه:":"Tunnels currently in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available"},"ورود به پنل مدیریت":"Sign in to the control panel","رمز عبور":"Password","ورود":"Sign in","مدیریت دامنه‌ها، DNS چندگانه و پایش اتصال Slipstream از روی لاگ":"Manage domains, multiple DNS resolvers, and monitor Slipstream connections from logs","اسکن DNS":"DNS Scanner","خروج":"Log out","کل تونل‌ها":"Total tunnels","متصل":"Connected","در انتظار اتصال مجدد":"Waiting to reconnect","محدوده پورت":"Port range","مدیریت DNS کلی":"Global DNS settings","ذخیره به‌عنوان DNS پیش‌فرض":"Save as default DNS","اعمال روی همه تونل‌ها":"Apply to all tunnels","افزودن دامنه":"Add domain","دامنه":"Domain","ها (هر خط یک مورد)":"(one per line)","پورت محلی (اختیاری)":"Local port (optional)","خودکار":"Automatic","گواهی PEM (اختیاری)":"PEM certificate (optional)","افزودن و اجرای تونل":"Add and start tunnel","ها به شکل گزینه‌های تکرارشونده":"resolvers as multiple entries","اجرا می‌شوند. وضعیت اتصال بر اساس پیام‌های خود Slipstream بررسی می‌شود: «connection ready»، «connection closed» و «client error».":"are used as repeated entries. Connection status is detected from Slipstream log messages: “connection ready”, “connection closed”, and “client error”.","لودبالانسر SOCKS5":"SOCKS5 Load Balancer","پورت خروجی لودبالانسر":"Load balancer listening port","وضعیت":"Status","فعال — پورت خروجی در حال سرویس‌دهی است":"Enabled — listening port is active","غیرفعال":"Disabled","فعال‌سازی لودبالانسر":"Enable load balancer","ذخیره تنظیمات":"Save settings","آدرس ورودی:":"Endpoint:","تونل‌های حاضر در چرخه:":"Backends in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available","تونل‌ها":"Tunnels","پورت محلی":"Local port","سلامت":"Health","حجم ترافیک":"Traffic","ویرایش DNS":"Edit DNS","عملیات":"Actions","تعداد خطا:":"Failures:","دریافتی:":"Received:","ارسالی:":"Sent:","مجموع:":"Total:","سرعت: —":"Speed: —","ریست حجم":"Reset traffic","ذخیره DNSها":"Save DNS","توقف دستی":"Stop manually","شروع":"Start","ری‌استارت":"Restart","لاگ":"Logs","حذف":"Delete","هنوز دامنه‌ای ثبت نشده است.":"No domains have been added yet.","منطق پایش سلامت":"Health monitoring logic","اجرای همه":"Start all","توقف همه":"Stop all","ری‌استارت همه فعال‌ها":"Restart all active","بازگشت به پنل":"Back to panel","تنظیم اسکن":"Scanner settings","دامنه Slipstream":"Slipstream domain","پورت DNS (برای همه IPها)":"DNS port (for all IPs)","تعداد اسکن هم‌زمان (Worker)":"Concurrent workers","هسته‌های CPU سرور:":"Server CPU cores:","مقدار پیشنهادی اولیه بر اساس CPU":"Initial recommended value based on CPU","مهلت تست هر DNS (ثانیه)":"Timeout per DNS (seconds)","فهرست IPهای DNS (هر خط فقط یک IP؛ محدودیت قبلی ۳۲ مورد حذف شده)":"DNS IP list (one IP per line; the previous 32-item limit has been removed)","نام کاربری SOCKS5 (برای اتصال اصلی)":"SOCKS5 username (for upstream connection)","رمز عبور SOCKS5 (برای اتصال اصلی)":"SOCKS5 password (for upstream connection)","مسیر گواهی PEM (اختیاری)":"PEM certificate path (optional)","دامنه مقصد تست":"Test destination domain","شروع اسکن دومرحله‌ای":"Start two-stage scan","توقف اسکن":"Stop scan","پیشرفت اسکن":"Scan progress","موفق":"Successful","ناموفق":"Failed","نتیجه":"Result","زمان":"Time","جزئیات":"Details","هنوز بررسی نشده است.":"Not tested yet.","مرتب‌سازی Latency: کم به زیاد":"Sort latency: low to high","کپی DNSهای نهایی":"Copy successful DNS","کپی DNSهای Ping موفق":"Copy Ping-successful DNS","انتخاب":"Select","اتصال HTTPS گوگل":"Google HTTPS connection","هنوز نتیجه‌ای وجود ندارد.":"No results yet.","پاسخ داد":"Responded","متصل شد":"Connected","مرحله ۱:":"Stage 1:","مرحله ۲:":"Stage 2:","مرحله اول: Ping DNSها":"Stage 1: Ping DNS resolvers","مرحله دوم: تست کامل تونل و HTTPS گوگل با احراز هویت SOCKS5":"Stage 2: Full tunnel and Google HTTPS test with SOCKS5 authentication","یک‌بار Ping از تمام IPهای DNS گرفته می‌شود.":"All DNS IPs are pinged once.","هنوز اسکن شروع نشده است.":"Scan has not started yet.","اسکن متوقف شد.":"Scan stopped.","اسکن دومرحله‌ای به پایان رسید.":"Two-stage scan completed.","ابتدا حداقل یک DNS را انتخاب کن.":"Select at least one DNS first.","شروع اسکن ناموفق بود":"Failed to start scan","خطا در ارتباط با پنل":"Panel connection error"};
 const fragments={...{"فعال‌سازی احراز هویت SOCKS5 این تونل":"Enable SOCKS5 authentication for this tunnel","اعمال احراز هویت SOCKS5 روی همه تونل‌های این گروه":"Apply SOCKS5 authentication to all tunnels in this group","نام کاربری ورودی SOCKS5":"Incoming SOCKS5 username","رمز عبور ورودی SOCKS5":"Incoming SOCKS5 password","احراز هویت SOCKS5":"SOCKS5 authentication","ذخیره و ری‌استارت":"Save and restart","برای تغییر رمز وارد کنید":"Enter a new password to change it","تونل‌های حاضر در چرخه:":"Tunnels currently in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available"},
   ...{"🌐 مدیریت DNS کلی":"🌐 Global DNS Settings","＋ افزودن دامنه":"＋ Add Domain","DNS Resolverهای عمومی (هر خط یک مورد، فرمت IP:PORT)":"Public DNS resolvers (one per line, IP:PORT format)","DNS Resolverهای (هر خط یک مورد)":"DNS resolvers (one per line)","DNS Resolverها (هر خط یک مورد)":"DNS resolvers (one per line)","⚖ لودبالانسر SOCKS5":"⚖ SOCKS5 Load Balancer","🔎 اسکن DNS برای Slipstream":"🔎 DNS Scanner for Slipstream","هسته‌های CPU سرور:":"Server CPU cores:","مقدار پیشنهادی اولیه بر اساس CPU":"Initial recommended value based on CPU"},"ذخیره پیش‌فرض فقط روی دامنه‌هایی که از این به بعد اضافه می‌کنی اثر دارد.":"Saving the default only affects domains added from now on.","«اعمال روی همه» DNS تمام تونل‌های فعلی را جایگزین می‌کند و تونل‌های فعال را یکی‌یکی ری‌استارت می‌کند.":"“Apply to all” replaces DNS settings on all existing tunnels and restarts active tunnels one by one.","برای تنظیم متفاوت هر تونل، از بخش ویرایش DNS همان ردیف استفاده کن.":"To use different DNS settings per tunnel, use Edit DNS in that tunnel’s row.","تمام تونل‌های ثبت‌شده، حتی موارد متوقف‌شده، اجرا شوند؟":"Start all registered tunnels, including stopped ones?","تمام تونل‌ها متوقف شوند؟ اتصال کاربران همه تونل‌ها قطع خواهد شد.":"Stop all tunnels? All tunnel users will be disconnected.","تمام تونل‌های فعال ری‌استارت شوند؟ اتصال کاربران این تونل‌ها موقتاً قطع می‌شود.":"Restart all active tunnels? Users will be temporarily disconnected.","هر اتصال جدید به روش Round Robin به یکی از تونل‌های سالم و فعال متصل می‌شود.":"Each new connection is assigned to a healthy, active tunnel using round-robin.","تونل‌های ناسالم یا غیرقابل‌دسترسی از چرخه خارج می‌شوند و پس از ۵ دقیقه، در صورت سالم‌بودن، دوباره قابل انتخاب خواهند بود.":"Unhealthy or unreachable tunnels are removed from rotation and may rejoin after 5 minutes if healthy.","احراز هویت SOCKS همانند تونل مقصد عبور داده می‌شود؛ این بخش دست‌دهی SOCKS5 را تغییر نمی‌دهد.":"SOCKS authentication is passed through to the destination tunnel; this does not alter the SOCKS5 handshake.","حجم و سرعت بر اساس حسابداری IP اختصاصی systemd برای هر سرویس است.":"Traffic volume and speed use systemd per-service IP accounting.","سرعت با نمونه‌گیری هر ۱۰ ثانیه محاسبه می‌شود.":"Speed is calculated using samples taken every 10 seconds.","هر ۱۰ ثانیه لاگ اختصاصی هر سرویس بررسی می‌شود.":"Each service’s dedicated log is checked every 10 seconds.","پیام «connection closed» یا «client error» یک مهلت بازیابی ۳۰ ثانیه‌ای ایجاد می‌کند؛":"A “connection closed” or “client error” message starts a 30-second recovery window.","اگر در این مدت «connection ready» دیده شود، خطا رفع‌شده تلقی می‌شود.":"If “connection ready” appears during this period, the error is considered resolved.","در غیر این صورت، یا در صورت خروج پردازش/خطای «address already in use»، همان تونل متوقف و پس از ۵ دقیقه دوباره اجرا می‌شود.":"Otherwise, or if the process exits or “address already in use” occurs, the tunnel is stopped and restarted after 5 minutes.","این منطق مطابق اسکریپت مدیریت ارسالی شماست و به پاسخ SOCKS5 وابسته نیست.":"This follows the management script logic and does not depend on a SOCKS5 response.","دو مرحله: Ping DNSها و تست کامل SOCKS5 (با یا بدون احراز هویت) از طریق Slipstream تا Google":"Two stages: DNS ping checks, then a full authenticated SOCKS5 test through Slipstream to Google.","فقط IPهایی که در مرحله اول Ping موفق داشته‌اند وارد تست کامل مرحله دوم می‌شوند؛":"Only DNS IPs that pass the stage-one ping are tested in stage two.","برای هرکدام یک Slipstream موقت اجرا می‌شود و پس از آماده‌شدن تونل، اسکنر مستقیماً به Listener محلی وصل می‌شود،":"A temporary Slipstream client is started for each DNS. Once the tunnel is ready, the scanner connects directly to its local listener,","روش Username/Password را در دست‌دهی SOCKS5 مذاکره می‌کند":"negotiates the SOCKS5 Username/Password authentication method","و همان نام کاربری و رمز را از داخل تونل برای SOCKS5 سمت سرور می‌فرستد؛ سپس درخواست HTTPS به":"and sends the same credentials through the tunnel to the server-side SOCKS5 proxy; it then sends an HTTPS request to","را عبور می‌دهد. پاسخ TLS معتبر و HTTP 204 از":"A valid TLS response and HTTP 204 from","لازم است تا DNS سالم اعلام شود.":"are required for a DNS resolver to be marked healthy.","نتیجه Ping تعیین می‌کند کدام IP به مرحله دوم راه پیدا کند؛":"Ping results determine which IPs proceed to stage two;","IPهایی که Ping ناموفق دارند در مرحله دوم آزمایش نمی‌شوند.":"IPs that fail ping are not tested in stage two.","اعتبارنامه‌ها ذخیره نمی‌شوند و فقط در حافظه همان اسکن استفاده می‌شوند.":"Credentials are not stored and are used only in memory during the scan.","Latency زمان کامل تا پاسخ Google است.":"Latency measures the full time until Google responds.","تعداد Workerها سقف کارهای هم‌زمان هر مرحله است.":"Worker count sets the maximum number of concurrent tasks in each stage.","تونل‌های اصلی ری‌استارت یا تغییر نمی‌کنند.":"The main tunnels are not restarted or modified.","نتایج موفق به‌صورت پیش‌فرض بر اساس کمترین Latency نمایش داده می‌شوند؛ برای انتخاب، تیک کنار DNS را بزن.":"Successful results are sorted by lowest latency by default; tick the checkbox beside a DNS to select it.","در مرحله دوم فقط DNSهایی آزمایش می‌شوند که در مرحله اول پاسخ Ping داده‌اند.":"All entered DNS resolvers are tested regardless of ping results.","پس از پایان اسکن DNSهای سالم اینجا نمایش داده می‌شوند.":"Healthy DNS resolvers will appear here after the scan completes."};
 const keys=Object.keys(fragments).sort((a,b)=>b.length-a.length);
 const originals=new WeakMap(), attrOriginals=new WeakMap();
 let lang=localStorage.getItem('slipstream-panel-language')||'fa';
 function translate(s){
   if(Object.prototype.hasOwnProperty.call(exact,s.trim()))return s.replace(s.trim(),exact[s.trim()]);
   let out=s;
   for(const k of keys)if(out.includes(k))out=out.split(k).join(fragments[k]);
   return out;
 }
 function walk(root,fn){
   const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,{
     acceptNode(n){const p=n.parentElement;if(!p||/^(SCRIPT|STYLE|NOSCRIPT|TEXTAREA|INPUT|PRE|CODE)$/.test(p.tagName))return NodeFilter.FILTER_REJECT;return NodeFilter.FILTER_ACCEPT;}
   });
   let n;while(n=walker.nextNode())fn(n);
 }
 function renderText(n){
   if(!originals.has(n))originals.set(n,n.nodeValue);
   const base=originals.get(n);
   n.nodeValue=lang==='en'?translate(base):base;
 }
 function renderAttrs(root){
   const nodes=[root,...root.querySelectorAll('*')];
   for(const el of nodes){
     if(!el||!el.getAttribute)continue;
     let saved=attrOriginals.get(el);if(!saved){saved={};attrOriginals.set(el,saved);}
     for(const a of ['placeholder','title','aria-label']){
       if(!el.hasAttribute(a)&&!(a in saved))continue;
       if(!(a in saved))saved[a]=el.getAttribute(a);
       if(saved[a]!==null)el.setAttribute(a,lang==='en'?translate(saved[a]):saved[a]);
     }
   }
 }
 function render(root=document.body){
   walk(root,renderText);
   renderAttrs(root);
   document.documentElement.lang=lang;document.documentElement.dir=lang==='en'?'ltr':'rtl';
   const b=document.getElementById('languageSwitch');if(b)b.textContent=lang==='en'?'🇮🇷 فارسی':'🇬🇧 English';
 }
 const button=document.createElement('button');button.id='languageSwitch';button.type='button';
 button.addEventListener('click',()=>{
   lang=lang==='en'?'fa':'en';localStorage.setItem('slipstream-panel-language',lang);
   observer.disconnect();render();observer.observe(document.body,{childList:true,subtree:true});
 });
 document.body.appendChild(button);
 const observer=new MutationObserver(records=>{
   observer.disconnect();
   for(const rec of records){
     if(rec.type==='characterData')renderText(rec.target);
     else rec.addedNodes.forEach(n=>{if(n.nodeType===Node.TEXT_NODE)renderText(n);else if(n.nodeType===Node.ELEMENT_NODE){walk(n,renderText);renderAttrs(n);}});
   }
   observer.takeRecords();observer.observe(document.body,{childList:true,subtree:true});
 });
 render();observer.observe(document.body,{childList:true,subtree:true});
})();
</script></body></html>'''

def db():
    os.makedirs(APP,exist_ok=True); c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS tunnels(id INTEGER PRIMARY KEY,domain TEXT UNIQUE,resolver TEXT,port INTEGER UNIQUE,cert TEXT DEFAULT '',enabled INTEGER NOT NULL DEFAULT 1,health_state TEXT NOT NULL DEFAULT 'recovering',retry_at REAL,last_started REAL,last_check REAL,last_error TEXT DEFAULT '',failure_count INTEGER NOT NULL DEFAULT 0,last_down REAL,auth_enabled INTEGER NOT NULL DEFAULT 0,auth_username TEXT DEFAULT '',auth_password TEXT DEFAULT '',upstream_username TEXT DEFAULT '',upstream_password TEXT DEFAULT '')")
    cols={r['name'] for r in c.execute('PRAGMA table_info(tunnels)')}
    for n,d in {'enabled':'INTEGER NOT NULL DEFAULT 1','health_state':"TEXT NOT NULL DEFAULT 'recovering'",'retry_at':'REAL','last_started':'REAL','last_check':'REAL','last_error':"TEXT DEFAULT ''",'failure_count':'INTEGER NOT NULL DEFAULT 0','last_down':'REAL','auth_enabled':'INTEGER NOT NULL DEFAULT 0','auth_username':"TEXT DEFAULT ''",'auth_password':"TEXT DEFAULT ''",'upstream_username':"TEXT DEFAULT ''",'upstream_password':"TEXT DEFAULT ''",'upstream_auth_disabled':'INTEGER NOT NULL DEFAULT 0','last_probe_ok':'INTEGER DEFAULT -1','last_probe_ms':'REAL DEFAULT 0','last_probe_ts':'INTEGER DEFAULT 0'}.items():
        if n not in cols:c.execute(f'ALTER TABLE tunnels ADD COLUMN {n} {d}')
    c.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_port',?)",(str(LB_DEFAULT_PORT),))
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_enabled','1')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_strategy','rr')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('tg_token','')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('tg_chat','')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_upstream_username','')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_upstream_password','')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lb_upstream_auth_disabled','0')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('global_resolvers','1.1.1.1:53')")
    c.execute('CREATE TABLE IF NOT EXISTS traffic_stats(tunnel_id INTEGER PRIMARY KEY, rx_total INTEGER NOT NULL DEFAULT 0, tx_total INTEGER NOT NULL DEFAULT 0, last_rx INTEGER NOT NULL DEFAULT 0, last_tx INTEGER NOT NULL DEFAULT 0, last_sample REAL, rx_rate REAL NOT NULL DEFAULT 0, tx_rate REAL NOT NULL DEFAULT 0)')
    c.commit();return c

def get_setting(key, default=None):
    c=db(); row=c.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone(); c.close()
    return row['value'] if row else default

def set_settings(**values):
    c=db()
    for k,v in values.items(): c.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(k,str(v)))
    c.commit(); c.close()

def lb_backends():
    c=db(); rows=c.execute("SELECT id,port FROM tunnels WHERE enabled=1 AND health_state='connected' ORDER BY port").fetchall(); c.close()
    now=time.time(); good=[]
    for row in rows:
        port=int(row['port']); until=LB_QUARANTINED.get(port,0)
        if until>now: continue
        if until: LB_QUARANTINED.pop(port,None)
        good.append(port)
    return good

def choose_backend():
    global LB_RR_INDEX
    candidates=lb_backends()
    if not candidates: return None
    strategy=get_setting('lb_strategy','rr')
    if strategy=='least':
        with LB_ACTIVE_LOCK:
            ordered=sorted(candidates,key=lambda p:(LB_ACTIVE.get(p,0),p))
    else:
        with LB_LOCK:
            start=LB_RR_INDEX % len(candidates)
            ordered=candidates[start:]+candidates[:start]
            LB_RR_INDEX=(LB_RR_INDEX+1) % max(1,len(candidates))
    # Failed TCP connects are quarantined for 5 minutes.
    for port in ordered:
        try:
            upstream=socket.create_connection(('127.0.0.1',port),timeout=1.5)
            upstream.settimeout(None)
            with LB_ACTIVE_LOCK:
                LB_ACTIVE[port]+=1
            return port,upstream
        except OSError:
            LB_QUARANTINED[port]=time.time()+LB_QUARANTINE
    return None

def lb_recv_exact(sock, size):
    data=bytearray()
    while len(data)<size:
        chunk=sock.recv(size-len(data))
        if not chunk:
            raise ConnectionError('SOCKS5 peer disconnected')
        data.extend(chunk)
    return bytes(data)

def lb_send_failure(client, code=1):
    try:
        client.sendall(bytes((5,code,0,1,0,0,0,0,0,0)))
    except OSError:
        pass

class LBHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client=self.request
        upstream=None
        picked=None
        try:
            client.settimeout(30)
            greeting=lb_recv_exact(client,2)
            if greeting[0]!=5 or greeting[1]<1:
                return
            methods=lb_recv_exact(client,greeting[1])
            # Accept standard SOCKS5 no-auth and RFC1929. Preserve client
            # credentials so they can be passed through to the selected tunnel
            # when no tunnel/LB destination credentials are configured.
            client_username=None
            client_password=None
            if 2 in methods:
                client.sendall(b'\x05\x02')
                if lb_recv_exact(client,1)!=b'\x01':
                    return
                ulen=lb_recv_exact(client,1)[0]
                if not 1<=ulen<=255:
                    client.sendall(b'\x01\x01')
                    return
                client_username=lb_recv_exact(client,ulen)
                plen=lb_recv_exact(client,1)[0]
                if not 1<=plen<=255:
                    client.sendall(b'\x01\x01')
                    return
                client_password=lb_recv_exact(client,plen)
                client.sendall(b'\x01\x00')
            elif 0 in methods:
                client.sendall(b'\x05\x00')
            else:
                client.sendall(b'\x05\xff')
                return

            picked=choose_backend()
            if not picked:
                lb_send_failure(client,1)
                return
            port,upstream=picked
            picked=port
            upstream.settimeout(30)

            c=db()
            backend=c.execute('SELECT auth_enabled,auth_username,auth_password,upstream_username,upstream_password,upstream_auth_disabled FROM tunnels WHERE port=?',(port,)).fetchone()
            c.close()
            if not backend:
                lb_send_failure(client,1)
                return

            # Explicitly cleared tunnel credentials disable auth for that tunnel.
            # Otherwise a cleared LB default disables auth only when the tunnel has no own credentials.
            tunnel_has_credentials=bool(backend['upstream_username'] and backend['upstream_password'])
            lb_auth_disabled=get_setting('lb_upstream_auth_disabled','0')=='1'
            lb_username=get_setting('lb_upstream_username','') or ''
            lb_password=get_setting('lb_upstream_password','') or ''
            lb_has_credentials=bool(lb_username and lb_password and not lb_auth_disabled)
            client_has_credentials=bool(client_username and client_password)
            force_no_auth=bool(backend['upstream_auth_disabled']) or not (tunnel_has_credentials or lb_has_credentials or client_has_credentials)
            if force_no_auth:
                upstream.sendall(b'\x05\x01\x00')
            else:
                upstream.sendall(b'\x05\x02\x00\x02')
            selected=lb_recv_exact(upstream,2)
            if selected[0]!=5 or selected[1] not in ((0,) if force_no_auth else (0,2)):
                lb_send_failure(client,1)
                return
            if selected[1]==2:
                if backend['auth_enabled']:
                    # This backend is a panel SOCKS5 auth gateway. Validate the
                    # Sanaei client's credentials against that tunnel's own
                    # inbound account, then authenticate to the gateway with it.
                    expected_user=(backend['auth_username'] or '').encode('utf-8')
                    expected_pass=(backend['auth_password'] or '').encode('utf-8')
                    if (not client_username or not client_password or
                        not hmac.compare_digest(client_username,expected_user) or
                        not hmac.compare_digest(client_password,expected_pass)):
                        client.sendall(b'\x01\x01')
                        return
                    backend_user=expected_user
                    backend_pass=expected_pass
                elif tunnel_has_credentials:
                    backend_username=backend['upstream_username'] or ''
                    backend_password=backend['upstream_password'] or ''
                    backend_user=backend_username.encode('utf-8')
                    backend_pass=backend_password.encode('utf-8')
                elif lb_has_credentials:
                    backend_user=lb_username.encode('utf-8')
                    backend_pass=lb_password.encode('utf-8')
                else:
                    if not client_username or not client_password:
                        lb_send_failure(client,1)
                        return
                    backend_user=client_username
                    backend_pass=client_password
                if not (1<=len(backend_user)<=255 and 1<=len(backend_pass)<=255):
                    lb_send_failure(client,1)
                    return
                upstream.sendall(b'\x01'+bytes((len(backend_user),))+backend_user+
                                 bytes((len(backend_pass),))+backend_pass)
                auth_reply=lb_recv_exact(upstream,2)
                if auth_reply!=b'\x01\x00':
                    lb_send_failure(client,2)
                    return
            client.settimeout(120)
            upstream.settimeout(120)
            peers=[client,upstream]
            while True:
                readable,_,_=select.select(peers,[],[],None)
                for src in readable:
                    dst=upstream if src is client else client
                    data=src.recv(65536)
                    if not data:
                        return
                    dst.sendall(data)
        except (OSError,ValueError,ConnectionError):
            lb_send_failure(client,1)
        finally:
            if upstream:
                try:
                    upstream.close()
                except Exception:
                    pass
            if picked is not None:
                with LB_ACTIVE_LOCK:
                    LB_ACTIVE[picked]=max(0,LB_ACTIVE[picked]-1)

class LBThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True
    block_on_close=False

def lb_supervisor():
    global LB_SERVER,LB_SERVER_PORT
    while True:
        try:
            enabled=get_setting('lb_enabled','1')=='1'
            try: desired=int(get_setting('lb_port',str(LB_DEFAULT_PORT)))
            except (TypeError,ValueError): desired=LB_DEFAULT_PORT
            with LB_LOCK:
                current=LB_SERVER; current_port=LB_SERVER_PORT
            if current and (not enabled or desired!=current_port):
                try: current.shutdown(); current.server_close()
                except Exception: pass
                with LB_LOCK: LB_SERVER=None; LB_SERVER_PORT=None
                current=None
            if enabled and current is None and 1<=desired<=65535:
                try:
                    server=LBThreadingServer(('0.0.0.0',desired),LBHandler)
                    thread=threading.Thread(target=server.serve_forever,daemon=True,name='slipstream-lb-server')
                    thread.start()
                    with LB_LOCK: LB_SERVER=server; LB_SERVER_PORT=desired
                    print(f'[load-balancer] listening on 0.0.0.0:{desired}',flush=True)
                except OSError as e:
                    print(f'[load-balancer] cannot listen on {desired}: {e}',flush=True)
        except Exception as e:
            print(f'[load-balancer-supervisor] {type(e).__name__}: {e}',flush=True)
        time.sleep(2)

def csrf_token():
    if 'csrf' not in session:session['csrf']=secrets.token_urlsafe(24)
    return session['csrf']
def check_csrf():
    if not hmac.compare_digest(str(request.form.get('csrf','')),str(session.get('csrf',''))):abort(400)
def require_login(fn):
    @wraps(fn)
    def w(*a,**k):
        if session.get('logged') is not True:return redirect('/login')
        return fn(*a,**k)
    return w
def require_api_key(fn):
    @wraps(fn)
    def wrapped(*args,**kwargs):
        supplied=request.headers.get('X-API-Key','').strip()
        authorization=request.headers.get('Authorization','')
        if not supplied and authorization.lower().startswith('bearer '):
            supplied=authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied.encode(),API_TOKEN.encode()):
            return jsonify(error='Unauthorized'),401
        return fn(*args,**kwargs)
    return wrapped

def valid_domain(s):
    return len(s)<=253 and re.fullmatch(r'(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}',s or '') is not None
def valid_resolver(s):
    try:
        host,port=s.rsplit(':',1)
        if host.startswith('[') and host.endswith(']'):host=host[1:-1]
        ipaddress.ip_address(host)
        return port.isdigit() and 1<=int(port)<=65535
    except Exception:return False
def parse_resolvers(raw):
    a=[]
    for x in (raw or '').replace(',','\n').splitlines():
        x=x.strip()
        if x and x not in a:a.append(x)
    if not a or any(not valid_resolver(x) for x in a):raise ValueError('DNS نامعتبر است؛ هر خط باید IP:PORT معتبر باشد.')
    return a

def parse_scan_resolvers(raw,port):
    if not 1<=port<=65535:raise ValueError('پورت DNS باید بین ۱ تا ۶۵۵۳۵ باشد.')
    items=[]
    for raw_line in (raw or '').replace(',','\n').splitlines():
        line=raw_line.strip()
        if not line:continue
        try:ip=ipaddress.ip_address(line)
        except ValueError:raise ValueError(f'IP نامعتبر است: {line} (فقط IP وارد کن؛ پورت جداگانه تعیین می‌شود)')
        value=f'[{ip.compressed}]:{port}' if ip.version==6 else f'{ip.compressed}:{port}'
        if value not in items:items.append(value)
    if not items:raise ValueError('حداقل یک IP برای اسکن وارد کن.')
    if len(items)>10000:raise ValueError('در هر اسکن حداکثر ۱۰٬۰۰۰ IP مجاز است تا حافظه پنل بیش از حد مصرف نشود.')
    return items
def unit(i):return f'slipstream-client-{i}'
def ctl(*a):return subprocess.run(['/usr/bin/systemctl',*a],capture_output=True,text=True,timeout=15)
def active(i):return ctl('is-active','--quiet',unit(i)).returncode==0
def update(i,**f):
    allowed={'enabled','health_state','retry_at','last_started','last_check','last_error','failure_count','last_down','resolver','auth_enabled','auth_username','auth_password','upstream_username','upstream_password','upstream_auth_disabled','last_probe_ok','last_probe_ms','last_probe_ts'}
    if not set(f)<=allowed:raise ValueError('bad update')
    c=db();c.execute('UPDATE tunnels SET '+','.join(k+'=?' for k in f)+' WHERE id=?',(*f.values(),i));c.commit();c.close()
def log_path(r):
    return os.path.join(LOGDIR, f"{r['port']}.log")

def reset_log_cursor(r):
    path=log_path(r)
    try:
        LOG_OFFSETS[r['id']]=os.path.getsize(path)
    except OSError:
        LOG_OFFSETS[r['id']]=0
    SUSPECT_SINCE.pop(r['id'],None)

def read_new_log_lines(r):
    path=log_path(r); i=r['id']
    try:
        size=os.path.getsize(path)
        offset=LOG_OFFSETS.get(i,0)
        if size<offset:offset=0
        with open(path,'r',encoding='utf-8',errors='replace') as f:
            f.seek(offset); data=f.read(); LOG_OFFSETS[i]=f.tell()
        return data.splitlines()
    except FileNotFoundError:
        return []

def make_unit(r, reload_systemd=True):
    # With per-tunnel auth enabled, Slipstream listens privately and the
    # SOCKS gateway validates/injects credentials. With auth disabled,
    # remove the gateway entirely and let Slipstream expose the SOCKS port.
    auth_enabled=bool(r['auth_enabled'])
    public_port=int(r['port'])
    internal_port=public_port+20000 if auth_enabled else public_port
    args=[BIN,'--domain',r['domain']]
    for dns in parse_resolvers(r['resolver']):args += ['--resolver',dns]
    args += ['--tcp-listen-host',LOCAL_HOST,'--tcp-listen-port',str(internal_port)]
    if r['cert']:args += ['--cert',r['cert']]
    os.makedirs(LOGDIR,exist_ok=True)
    try:
        u=pwd.getpwnam('slipstream'); os.chown(LOGDIR,u.pw_uid,u.pw_gid)
    except KeyError:raise RuntimeError('کاربر سیستم slipstream وجود ندارد؛ نصب پنل را بررسی کنید.')
    os.chmod(LOGDIR,0o750);lp=log_path(r)
    with open(lp,'a',encoding='utf-8'):pass
    os.chown(lp,u.pw_uid,u.pw_gid);os.chmod(lp,0o640)
    auth_unit=f'slipstream-auth-{r["id"]}'
    lines=['[Unit]',f'Description=Slipstream client {r["domain"]}','After=network-online.target','Wants=network-online.target']
    if auth_enabled:
        lines += [f'Wants={auth_unit}.service']
    lines += ['','[Service]','Type=simple','User=slipstream','Group=slipstream','ExecStart='+' '.join(shlex.quote(x) for x in args),'Restart=no','IPAccounting=yes',f'StandardOutput=append:{lp}','StandardError=inherit','NoNewPrivileges=true','PrivateTmp=true','ProtectSystem=strict','ProtectHome=true',f'ReadWritePaths={LOGDIR}','','[Install]','WantedBy=multi-user.target','']
    service_path=f'/etc/systemd/system/{unit(r["id"])}.service'
    with open(service_path,'w') as f:f.write('\n'.join(lines))
    os.chmod(service_path,0o644)

    cfgdir='/etc/slipstream-panel/tunnels'
    cfg=os.path.join(cfgdir,str(r['id'])+'.json')
    gateway_path=f'/etc/systemd/system/{auth_unit}.service'
    if auth_enabled:
        os.makedirs(cfgdir,mode=0o700,exist_ok=True);os.chmod(cfgdir,0o700)
        with open(cfg,'w',encoding='utf-8') as f:
            json.dump({'listen_host':LOCAL_HOST,'listen_port':public_port,'upstream_host':LOCAL_HOST,'upstream_port':internal_port,'auth_enabled':True,'username':r['auth_username'] or '','password':r['auth_password'] or ''},f)
        os.chmod(cfg,0o600)
        gateway=['[Unit]',f'Description=SOCKS5 authentication gateway for {r["domain"]}',f'After={unit(r["id"])}.service',f'PartOf={unit(r["id"])}.service','','[Service]','Type=simple','IPAccounting=yes',f'ExecStart=/usr/bin/python3 /opt/slipstream-panel/socks5-gateway.py {cfg}','Restart=always','RestartSec=2','NoNewPrivileges=true','PrivateTmp=true','ProtectSystem=strict','ProtectHome=true',f'ReadWritePaths={cfgdir}','','[Install]','WantedBy=multi-user.target','']
        with open(gateway_path,'w') as f:f.write('\n'.join(gateway))
        os.chmod(gateway_path,0o644)
    else:
        # Explicitly stop the old gateway before changing the listener port.
        # Do not rely on disable --now: stop and disable are separate here so
        # a stale running gateway cannot keep owning the public SOCKS port.
        stopped=ctl('stop',auth_unit)
        disabled=ctl('disable',auth_unit)
        still_active=ctl('is-active','--quiet',auth_unit).returncode==0
        if still_active:
            ctl('kill','--signal=SIGKILL',auth_unit)
            ctl('stop',auth_unit)
            still_active=ctl('is-active','--quiet',auth_unit).returncode==0
        if still_active:
            raise RuntimeError(f'سرویس احراز هویت {auth_unit} هنوز فعال است؛ پورت عمومی آزاد نشد.')
        for path in (gateway_path,cfg):
            try:os.remove(path)
            except FileNotFoundError:pass
    if reload_systemd:
        z=ctl('daemon-reload')
        if z.returncode!=0:
            raise RuntimeError((z.stderr or z.stdout).strip() or 'systemd daemon-reload failed')


@contextmanager
def tunnel_mutation_lock():
    # Thread lock plus flock protects against concurrent requests and multiple WSGI workers.
    with TUNNEL_MUTATION_LOCK:
        os.makedirs(APP,exist_ok=True)
        fd=os.open(APP+'/tunnel-mutations.lock',os.O_CREAT|os.O_RDWR,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd,fcntl.LOCK_UN)
            os.close(fd)

def _forget_tunnel_runtime_state(tunnel_id,port):
    LOG_OFFSETS.pop(int(tunnel_id),None)
    SUSPECT_SINCE.pop(int(tunnel_id),None)
    with TRAFFIC_LOCK:
        TRAFFIC_CACHE.pop(int(tunnel_id),None)
        TRAFFIC_CACHE.pop('_sampled_at',None)
    with LB_LOCK:
        LB_QUARANTINED.pop(int(port),None)

def _remove_tunnel_runtime(row):
    i=int(row['id']); names=(f'slipstream-auth-{i}',unit(i))
    for name in names:
        ctl('disable','--now',name);ctl('stop',name)
        ctl('kill','--kill-whom=all','--signal=SIGKILL',name)
        if ctl('is-active','--quiet',name).returncode==0:
            raise RuntimeError(f'{name} is still active')
    paths=(f'/etc/systemd/system/{names[0]}.service',
           f'/etc/systemd/system/{names[1]}.service',
           f'/etc/slipstream-panel/tunnels/{i}.json',log_path(row))
    for path in paths:
        try:os.remove(path)
        except FileNotFoundError:pass
    z=ctl('daemon-reload')
    if z.returncode:raise RuntimeError((z.stderr or z.stdout).strip() or 'systemd daemon-reload failed')
    ctl('reset-failed',*names)
    _forget_tunnel_runtime_state(i,int(row['port']))

def _restore_tunnel_snapshot(snapshot):
    i=int(snapshot['id'])
    c=db()
    try:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM tunnels WHERE id=?',(i,)).fetchone():
            data={k:v for k,v in snapshot.items() if k!='id'}
            cols=list(data)
            c.execute('INSERT INTO tunnels (id,'+','.join(cols)+') VALUES (?,'+','.join('?' for _ in cols)+')',
                      (i,)+tuple(data[k] for k in cols))
        c.commit()
    except Exception:
        c.rollback();raise
    finally:c.close()
    c=db();row=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    make_unit(row,reload_systemd=False)
    z=ctl('daemon-reload')
    if z.returncode:raise RuntimeError((z.stderr or z.stdout).strip() or 'daemon-reload rollback failed')
    if row['enabled']:
        reset_log_cursor(row);z=ctl('enable','--now',unit(i))
        if z.returncode:raise RuntimeError((z.stderr or z.stdout).strip() or 'old service restore failed')
    else:ctl('disable',unit(i))
    return row

def recreate_tunnel_credentials(tunnel_id,username=None,password=None,clear=False):
    # Credential clearing deliberately follows the same fresh-row semantics as
    # deleting and adding the tunnel again. Keep only its identity/transport
    # settings; reset per-tunnel inbound authentication to the /add defaults.
    with tunnel_mutation_lock():
        c=db()
        try:
            old=c.execute('SELECT * FROM tunnels WHERE id=?',(int(tunnel_id),)).fetchone()
        finally:
            c.close()
        if not old:
            raise LookupError('Tunnel not found')

        snapshot=dict(old)
        old_id=int(snapshot['id'])
        port=int(snapshot['port'])

        if clear:
            new_user=new_pass=''
            auth_disabled=1
        else:
            new_user=(username or '').strip()
            new_pass=password or ''
            if not new_user or not new_pass:
                raise ValueError('Both username and password are required; use DELETE to clear.')
            if len(new_user.encode())>255 or len(new_pass.encode())>255:
                raise ValueError('Credentials must be at most 255 bytes.')
            if (new_user==(snapshot.get('upstream_username') or '') and
                new_pass==(snapshot.get('upstream_password') or '') and
                not snapshot.get('upstream_auth_disabled',0)):
                return old_id,False
            auth_disabled=0

        enabled=int(snapshot.get('enabled',1))
        now=time.time()
        # Match /add's fresh database row defaults instead of copying stale
        # runtime/auth state from the old row. Preserve domain, DNS, port, cert.
        fresh_data={
            'domain':snapshot['domain'],
            'resolver':snapshot['resolver'],
            'port':port,
            'cert':snapshot.get('cert') or '',
            'enabled':enabled,
            'health_state':'recovering' if enabled else 'manual',
            'last_started':now if enabled else snapshot.get('last_started'),
            'upstream_username':new_user,
            'upstream_password':new_pass,
            'upstream_auth_disabled':auth_disabled
        }

        new_id=None
        stage='stopping and removing previous tunnel'
        try:
            print(f'[TUNNEL-REBUILD] old_id={old_id} stage={stage}',flush=True)
            _remove_tunnel_runtime(snapshot)

            stage='creating a fresh tunnel database record'
            c=db()
            try:
                c.execute('BEGIN IMMEDIATE')
                new_id=int(c.execute('SELECT COALESCE(MAX(id),0)+1 FROM tunnels').fetchone()[0])
                c.execute('DELETE FROM traffic_stats WHERE tunnel_id=?',(old_id,))
                c.execute('DELETE FROM tunnels WHERE id=?',(old_id,))
                cols=list(fresh_data)
                c.execute(
                    'INSERT INTO tunnels (id,'+','.join(cols)+') VALUES (?,'+','.join('?' for _ in cols)+')',
                    (new_id,)+tuple(fresh_data[k] for k in cols)
                )
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()

            stage='creating fresh systemd service'
            c=db()
            try:
                fresh=c.execute('SELECT * FROM tunnels WHERE id=?',(new_id,)).fetchone()
            finally:
                c.close()
            if not fresh:
                raise RuntimeError('Fresh tunnel record was not created')
            make_unit(fresh,reload_systemd=False)

            stage='reloading systemd'
            z=ctl('daemon-reload')
            if z.returncode:
                raise RuntimeError((z.stderr or z.stdout).strip() or 'systemd daemon-reload failed')
            ctl('reset-failed',unit(new_id))

            if enabled:
                stage='starting fresh tunnel service'
                reset_log_cursor(fresh)
                z=ctl('enable','--now',unit(new_id))
                if z.returncode:
                    raise RuntimeError((z.stderr or z.stdout).strip() or 'new tunnel service failed to start')
                if not active(new_id):
                    raise RuntimeError('New tunnel service is not active after start')
                update(new_id,enabled=1,health_state='recovering',retry_at=None,last_started=time.time(),last_error='')
            else:
                stage='leaving previously disabled tunnel stopped'
                ctl('disable',unit(new_id))
                update(new_id,enabled=0,health_state='manual',retry_at=None,last_error='')

            stage='verifying fresh tunnel settings'
            c=db()
            try:
                verified=c.execute(
                    'SELECT domain,resolver,port,cert,enabled,auth_enabled,auth_username,auth_password,'
                    'upstream_username,upstream_password,upstream_auth_disabled FROM tunnels WHERE id=?',
                    (new_id,)
                ).fetchone()
            finally:
                c.close()
            if not verified:
                raise RuntimeError('Fresh tunnel record is missing')
            if (verified['domain']!=snapshot['domain'] or
                verified['resolver']!=snapshot['resolver'] or
                int(verified['port'])!=port or
                (verified['cert'] or '')!=(snapshot.get('cert') or '') or
                int(verified['auth_enabled'] or 0)!=0 or
                (verified['auth_username'] or '')!='' or
                (verified['auth_password'] or '')!='' or
                (verified['upstream_username'] or '')!=new_user or
                (verified['upstream_password'] or '')!=new_pass or
                int(verified['upstream_auth_disabled'] or 0)!=auth_disabled):
                raise RuntimeError('Fresh tunnel verification failed: settings differ from the requested configuration')

            _forget_tunnel_runtime_state(old_id,port)
            _forget_tunnel_runtime_state(new_id,port)
            print(
                f'[TUNNEL-REBUILD] SUCCESS old_id={old_id} new_id={new_id} '
                f'domain={snapshot["domain"]} port={port} fresh_auth_defaults=1 '
                f'upstream_auth_disabled={auth_disabled}',
                flush=True
            )
            return new_id,True

        except Exception as error:
            rollback_error=None
            try:
                if new_id is not None:
                    c=db()
                    nr=None
                    try:
                        nr=c.execute('SELECT * FROM tunnels WHERE id=?',(new_id,)).fetchone()
                        if nr:
                            c.execute('DELETE FROM traffic_stats WHERE tunnel_id=?',(new_id,))
                            c.execute('DELETE FROM tunnels WHERE id=?',(new_id,))
                        c.commit()
                    finally:
                        c.close()
                    if nr:
                        try:
                            _remove_tunnel_runtime(dict(nr))
                        except Exception:
                            pass

                _restore_tunnel_snapshot(snapshot)
                _forget_tunnel_runtime_state(old_id,port)
            except Exception as restore_error:
                rollback_error=str(restore_error)

            message=f'Tunnel rebuild failed during {stage}: {error}'
            if rollback_error:
                message+='; rollback failed: '+rollback_error
            else:
                message+='; previous tunnel restored'
            print(
                f'[TUNNEL-REBUILD] FAILED old_id={old_id} stage={stage} '
                f'error={error} rollback_error={rollback_error}',
                flush=True
            )
            raise RuntimeError(message) from error
def delete_tunnel_fully(tunnel_id):
    with tunnel_mutation_lock():
        c=db();row=c.execute('SELECT * FROM tunnels WHERE id=?',(int(tunnel_id),)).fetchone();c.close()
        if not row:raise LookupError('Tunnel not found')
        snapshot=dict(row);_remove_tunnel_runtime(snapshot)
        c=db()
        try:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM traffic_stats WHERE tunnel_id=?',(int(tunnel_id),))
            c.execute('DELETE FROM tunnels WHERE id=?',(int(tunnel_id),))
            c.commit()
        except Exception:
            c.rollback()
            try:_restore_tunnel_snapshot(snapshot)
            except Exception as restore_error:raise RuntimeError('Delete failed and service rollback failed: '+str(restore_error))
            raise
        finally:c.close()
        _forget_tunnel_runtime_state(tunnel_id,int(snapshot['port']))
        return snapshot

def start(r):
    make_unit(r);reset_log_cursor(r);ctl('enable',unit(r['id']));z=ctl('start',unit(r['id']))
    if z.returncode==0:
        update(r['id'],enabled=1,health_state='recovering',retry_at=None,last_started=time.time(),last_error='')
    else:
        now=time.time();update(r['id'],enabled=1,health_state='cooldown',retry_at=now+COOLDOWN,last_started=now,last_down=now,last_error=(z.stderr or z.stdout).strip() or 'systemd نتوانست تونل را اجرا کند.',failure_count=(r['failure_count'] or 0)+1)

def mark_tunnel_restarting(i,now=None):
    """A deliberate restart always cancels any pending five-minute cooldown."""
    now=now or time.time()
    SUSPECT_SINCE.pop(i,None)
    update(i,health_state='recovering',retry_at=None,last_started=now,last_check=now,last_error='')

def fail_tunnel(r,reason,now):
    i=r['id']
    ctl('stop',unit(i))
    SUSPECT_SINCE.pop(i,None)
    update(i,health_state='cooldown',retry_at=now+COOLDOWN,last_error=reason,last_down=now,last_check=now,failure_count=(r['failure_count'] or 0)+1)
    alert('🔴 تونل افتاد\\nدامنه: %s\\nپورت: %s\\nعلت: %s'%(r['domain'],r['port'],str(reason)[:160]),key='down-%s'%r['id'])

def refresh_existing_units():
    """Rewrite existing units to capture stdout/stderr in per-tunnel logs, then restart enabled ones."""
    c=db(); rows=c.execute('SELECT * FROM tunnels ORDER BY id').fetchall(); c.close()
    for r in rows:
        make_unit(r)
    for r in rows:
        if r['enabled']:
            reset_log_cursor(r)
            z=ctl('restart',unit(r['id']))
            now=time.time()
            if z.returncode==0:
                update(r['id'],health_state='recovering',retry_at=None,last_started=now,last_error='')
            else:
                update(r['id'],health_state='cooldown',retry_at=now+COOLDOWN,last_started=now,last_down=now,last_error=(z.stderr or z.stdout).strip(),failure_count=(r['failure_count'] or 0)+1)


TRAFFIC_CACHE = {}
TRAFFIC_LOCK = threading.RLock()
TRAFFIC_SAMPLE_SECONDS = 10

def read_systemd_traffic(rows):
    """Read all per-unit cgroup IP counters in one systemctl invocation."""
    if not rows:
        return {}
    names=[f'slipstream-auth-{r["id"]}.service' for r in rows]
    cmd=['/usr/bin/systemctl','show','--no-pager',
         '--property=Id','--property=IPAccounting',
         '--property=IPIngressBytes','--property=IPEgressBytes','--',*names]
    try:
        p=subprocess.run(cmd,capture_output=True,text=True,timeout=12)
        if p.returncode != 0:
            return {}
        result={}; current={}
        for line in p.stdout.splitlines()+['']:
            if not line.strip():
                if current.get('Id'):
                    try:
                        result[current['Id'].removesuffix('.service')]=(
                            int(current.get('IPIngressBytes','0')),
                            int(current.get('IPEgressBytes','0')),
                            current.get('IPAccounting','no').lower() in ('yes','true','1'))
                    except (ValueError,TypeError):
                        pass
                current={}
                continue
            if '=' in line:
                k,v=line.split('=',1);current[k]=v
        return result
    except (OSError,subprocess.TimeoutExpired):
        return {}

def sample_traffic(force=False):
    """Persist cumulative bytes and derive rates with a single low-frequency poll."""
    now=time.time()
    with TRAFFIC_LOCK:
        if not force and now-TRAFFIC_CACHE.get('_sampled_at',0)<TRAFFIC_SAMPLE_SECONDS:
            return
        c=db()
        rows=c.execute('SELECT id FROM tunnels').fetchall()
        counters=read_systemd_traffic(rows)
        for row in rows:
            i=int(row['id']); name=f'slipstream-auth-{i}'
            if name not in counters:
                TRAFFIC_CACHE[i]={'ready':False,'rx':0,'tx':0,'rx_rate':0,'tx_rate':0}
                continue
            rx,tx,enabled=counters[name]
            if not enabled:
                TRAFFIC_CACHE[i]={'ready':False,'rx':0,'tx':0,'rx_rate':0,'tx_rate':0}
                continue
            st=c.execute('SELECT * FROM traffic_stats WHERE tunnel_id=?',(i,)).fetchone()
            if st is None:
                c.execute('INSERT INTO traffic_stats(tunnel_id,last_rx,last_tx,last_sample) VALUES(?,?,?,?)',(i,rx,tx,now))
                rx_total=tx_total=0;rx_rate=tx_rate=0
            else:
                elapsed=max(0.001,now-(st['last_sample'] or now))
                drx=(rx-st['last_rx']) if rx>=st['last_rx'] else rx
                dtx=(tx-st['last_tx']) if tx>=st['last_tx'] else tx
                rx_total=st['rx_total']+max(0,drx)
                tx_total=st['tx_total']+max(0,dtx)
                rx_rate=max(0,drx)/elapsed
                tx_rate=max(0,dtx)/elapsed
                c.execute('UPDATE traffic_stats SET rx_total=?,tx_total=?,last_rx=?,last_tx=?,last_sample=?,rx_rate=?,tx_rate=? WHERE tunnel_id=?',
                          (rx_total,tx_total,rx,tx,now,rx_rate,tx_rate,i))
            TRAFFIC_CACHE[i]={'ready':True,'rx':int(rx_total),'tx':int(tx_total),
                              'rx_rate':float(rx_rate),'tx_rate':float(tx_rate)}
        c.commit();c.close()
        TRAFFIC_CACHE['_sampled_at']=now

def traffic_sampler():
    """Collect traffic counters independently so slow systemctl calls never delay log health checks."""
    while True:
        try:
            sample_traffic(force=True)
        except Exception as e:
            print(f'[traffic-sampler] {type(e).__name__}: {e}',flush=True)
        time.sleep(TRAFFIC_SAMPLE_SECONDS)

def traffic_snapshot(i):
    sample_traffic()
    with TRAFFIC_LOCK:
        return dict(TRAFFIC_CACHE.get(i,{'ready':False,'rx':0,'tx':0,'rx_rate':0,'tx_rate':0}))

def alert(message,key=None):
    if key:
        now=time.time()
        if now-ALERT_LAST.get(key,0)<ALERT_MIN_INTERVAL: return
        ALERT_LAST[key]=now
    try:
        ALERT_QUEUE.put_nowait(message)
    except queue.Full:
        print('[alert] queue full; dropping notification',flush=True)

def alert_worker():
    while True:
        message=ALERT_QUEUE.get()
        try:
            token=get_setting('tg_token','') or ''
            chat=get_setting('tg_chat','') or ''
            if not(token and chat):
                continue
            payload=urllib.parse.urlencode({'chat_id':chat,'text':message,'disable_web_page_preview':'true'}).encode()
            req=urllib.request.Request('https://api.telegram.org/bot%s/sendMessage'%token,data=payload)
            with urllib.request.urlopen(req,timeout=12) as response:
                response.read()
        except Exception as e:
            print('[alert] %s: %s'%(type(e).__name__,e),flush=True)
        finally:
            ALERT_QUEUE.task_done()

def probe_socks(port,timeout=None):
    timeout=PROBE_TIMEOUT if timeout is None else timeout
    started=time.monotonic()
    sock=None
    try:
        sock=socket.create_connection((LOCAL_HOST,int(port)),timeout=timeout)
        sock.settimeout(timeout)
        sock.sendall(b'\\x05\\x02\\x00\\x02')
        reply=b''
        while len(reply)<2:
            chunk=sock.recv(2-len(reply))
            if not chunk: break
            reply+=chunk
        ok=len(reply)==2 and reply[0]==5 and reply[1]!=0xff
        return ok,(time.monotonic()-started)*1000.0
    except OSError:
        return False,(time.monotonic()-started)*1000.0
    finally:
        if sock:
            try: sock.close()
            except OSError: pass

def health_prober():
    while True:
        try:
            c=db()
            rows=c.execute('SELECT id,port FROM tunnels WHERE enabled=1').fetchall()
            c.close()
            for row in rows:
                ok,ms=probe_socks(int(row['port']))
                update(row['id'],last_probe_ok=1 if ok else 0,last_probe_ms=round(ms,2),last_probe_ts=int(time.time()))
        except Exception as e:
            print('[probe] %s: %s'%(type(e).__name__,e),flush=True)
        time.sleep(max(1,PROBE_INTERVAL))

def monitor():
    while True:
        try:
            c=db();rows=c.execute('SELECT * FROM tunnels WHERE enabled=1').fetchall();c.close();now=time.time()
            # Health monitoring must not wait for systemd traffic accounting.
            # Traffic sampling runs independently in traffic_sampler().
            for r in rows:
                i=r['id'];retry=r['retry_at']
                if retry:
                    if now<retry:
                        if active(i):ctl('stop',unit(i))
                        continue
                    try:start(r)
                    except Exception as e:
                        update(i,health_state='cooldown',retry_at=time.time()+COOLDOWN,last_error=str(e),last_down=time.time(),failure_count=(r['failure_count'] or 0)+1)
                    continue

                # Match the supplied supervisor script: inspect Slipstream output itself.
                immediate_error=None
                for line in read_new_log_lines(r):
                    lower=line.lower()
                    if 'connection ready' in lower:
                        SUSPECT_SINCE.pop(i,None)
                        if r['health_state'] in ('recovering','cooldown','error'):
                            alert('🟢 تونل بازیابی شد\\nدامنه: %s\\nپورت: %s'%(r['domain'],r['port']),key='up-%s'%r['id'])
                        update(i,health_state='connected',last_check=now,last_error='')
                    elif 'address already in use' in lower:
                        immediate_error='پورت محلی قبلاً توسط برنامه دیگری اشغال شده است.'
                        break
                    elif 'connection closed' in lower or 'client error' in lower:
                        if i not in SUSPECT_SINCE:
                            SUSPECT_SINCE[i]=time.monotonic()
                            update(i,health_state='recovering',last_check=now,last_error=line[:1000])

                if immediate_error:
                    fail_tunnel(r,immediate_error,now);continue
                if not active(i):
                    # Give a newly started systemd service time to enter active state.
                    # During this grace period keep the UI in "checking" instead of cooldown.
                    started=r['last_started'] or now
                    if now-started<START_GRACE_SECONDS:
                        if r['health_state']!='recovering':
                            update(i,health_state='recovering',retry_at=None,last_check=now)
                        continue
                    fail_tunnel(r,'پردازش Slipstream خارج شد یا متوقف شد.',now);continue
                suspect=SUSPECT_SINCE.get(i)
                if suspect is not None and time.monotonic()-suspect>=ERROR_GRACE_SECONDS:
                    fail_tunnel(r,'پس از خطای connection، طی ۳۰ ثانیه پیام connection ready دریافت نشد.',now);continue
                # A running process with no error/readiness line remains in the starting state.
                c=db();state=c.execute('SELECT health_state FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
                if state and state['health_state'] not in ('connected','recovering'):
                    update(i,health_state='recovering',last_check=now)
        except Exception as e:
            # Keep the monitor alive; the panel service journal will show unexpected monitor errors.
            print(f'[health-monitor] {type(e).__name__}: {e}',flush=True)
        time.sleep(CHECK)
def tunnels():
    c=db();rows=c.execute('SELECT * FROM tunnels ORDER BY port').fetchall();out=[]
    for x in rows:
        d=dict(x);d['service']=unit(d['id']);d['health_text']='در انتظار اتصال مجدد' if d['health_state']=='cooldown' else ('در حال بررسی اتصال' if d['health_state']=='recovering' else ('پیام connection ready دریافت شده' if d['health_state']=='connected' else 'توسط مدیر متوقف شده'))
        out.append(d)
    c.close();return out

DNS_SCAN_HTML=r'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>اسکن DNS · Slipstream</title><style>
:root{color-scheme:dark;--txt:#edf4ff;--muted:#9aacc7;--green:#25c58b;--red:#ff667c;--blue:#438cff}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:linear-gradient(145deg,#080f1e,#101b30);color:var(--txt);font:15px/1.7 system-ui,-apple-system,"Segoe UI",sans-serif}.wrap{max-width:1200px;margin:0 auto;padding:28px 18px}.top,.actions{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.brand{font-size:25px;font-weight:850}.muted,.hint{color:var(--muted);font-size:13px}.card{background:#111d31;border:1px solid #263b59;border-radius:16px;padding:22px;margin:18px 0}h3{margin:0 0 15px}label{display:block;color:#b4c4da;font-size:13px;margin:10px 0 6px}textarea,input{width:100%;background:#091426;color:var(--txt);border:1px solid #2b4263;border-radius:10px;padding:12px;font:inherit}textarea{min-height:180px;direction:ltr;text-align:left;font-family:ui-monospace,Consolas,monospace}input{min-height:44px}button,.btn{border:0;border-radius:10px;padding:10px 15px;background:#3475dc;color:#fff;font-weight:750;cursor:pointer;text-decoration:none;display:inline-block}button.gray,.btn.gray{background:#263b58}button.danger{background:#713447}button:disabled{opacity:.5;cursor:not-allowed}.hint{background:#091426;padding:12px;border-radius:10px;margin-top:12px;line-height:1.9}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.stat{background:#0c1729;padding:14px;border-radius:12px;color:var(--muted)}.num{display:block;color:#fff;font-size:25px;font-weight:850}.formgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.tablewrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:650px}td,th{text-align:right;padding:11px;border-bottom:1px solid #263b59;font-size:13px}th{color:#9fb3cf}.ok{color:#70e5b5}.bad{color:#ff9cab}.dns{direction:ltr;text-align:left;font-family:monospace}.progress{height:9px;background:#091426;border-radius:20px;overflow:hidden;margin:12px 0}.bar{height:100%;width:0;background:linear-gradient(90deg,#438cff,#25c58b);transition:width .2s}.hidden{display:none}.section-title{display:flex;align-items:center;gap:8px;margin:20px 0 8px}.tag{font-size:11px;border:1px solid #2b4263;border-radius:20px;padding:2px 8px;color:#b4c4da}.small{font-size:12px;color:var(--muted)}.pick{width:18px;height:18px;min-height:0;accent-color:#438cff;cursor:pointer}.lat-tools{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:12px 0}@media(max-width:900px){.stats{grid-template-columns:repeat(3,1fr)}}@media(max-width:650px){.wrap{padding:16px 10px}.card{padding:15px}.stats{grid-template-columns:repeat(2,1fr)}.num{font-size:20px}}
</style></head><body><div class="wrap"><div class="top"><div><div class="brand">🔎 اسکن DNS برای Slipstream</div><div class="muted">دو مرحله: Ping DNSها و سپس تست کامل SOCKS5 با یا بدون احراز هویت از طریق Slipstream تا Google</div></div><a class="btn gray" href="/">بازگشت به پنل</a></div>
<div class="card"><h3>تنظیم اسکن</h3><form id="scanForm"><input type="hidden" id="csrf" value="{{csrf}}"><div class="formgrid"><div><label>دامنه Slipstream</label><input id="domain" placeholder="t.example.com" required></div><div><label>پورت DNS (برای همه IPها)</label><input id="dnsPort" type="number" min="1" max="65535" value="53" required></div><div><label>تعداد اسکن هم‌زمان (Worker)</label><input id="workers" type="number" min="1" max="32" value="{{default_workers}}" required><div class="small">هسته‌های CPU سرور: {{cpu_count}} · مقدار پیشنهادی اولیه بر اساس CPU</div></div><div><label>مهلت تست هر DNS (ثانیه)</label><input id="timeout" type="number" min="5" max="60" value="12"></div></div>
<label>فهرست IPهای DNS (هر خط فقط یک IP؛ محدودیت قبلی ۳۲ مورد حذف شده)</label><textarea id="resolvers" placeholder="1.1.1.1&#10;8.8.8.8&#10;9.9.9.9" required>{{global_resolvers}}</textarea><div class="formgrid"><div><label><input class="pick" type="checkbox" id="scanAuth" checked> تست با احراز هویت SOCKS5</label><input id="socksUser" autocomplete="off" placeholder="نام کاربری"></div><div><label>رمز عبور SOCKS5</label><input id="socksPass" type="password" autocomplete="new-password" placeholder="رمز عبور"></div><div><label>مسیر گواهی PEM (اختیاری)</label><input id="cert" placeholder="/etc/slipstream/cert.pem"></div><div><label>دامنه مقصد تست</label><input value="www.google.com:443 / HTTPS generate_204" readonly></div></div><div class="actions" style="justify-content:flex-start;margin-top:14px"><button type="submit" id="startBtn">شروع اسکن دومرحله‌ای</button><button type="button" class="danger hidden" id="stopBtn">توقف اسکن</button></div></form><div class="hint"><b>مرحله ۱:</b> یک‌بار Ping از تمام IPهای DNS گرفته می‌شود. <b>مرحله ۲:</b> فقط IPهایی که در مرحله اول Ping موفق داشته‌اند وارد تست کامل مرحله دوم می‌شوند؛ برای هرکدام یک Slipstream موقت اجرا می‌شود و پس از آماده‌شدن تونل، اسکنر مستقیماً به Listener محلی وصل می‌شود، روش Username/Password را در دست‌دهی SOCKS5 مذاکره می‌کند و همان نام کاربری و رمز را از داخل تونل برای SOCKS5 سمت سرور می‌فرستد؛ سپس درخواست HTTPS به <b>www.google.com:443</b> را عبور می‌دهد. پاسخ TLS معتبر و HTTP 204 از <b>/generate_204</b> لازم است تا DNS سالم اعلام شود. نتیجه Ping تعیین می‌کند کدام IP به مرحله دوم راه پیدا کند؛ IPهایی که Ping ناموفق دارند، در مرحله دوم کاملاً رد می‌شوند و هیچ تست Slipstream یا HTTPS روی آن‌ها اجرا نمی‌شود. اعتبارنامه‌ها ذخیره نمی‌شوند و فقط در حافظه همان اسکن استفاده می‌شوند. Latency زمان کامل تا پاسخ Google است. تعداد Workerها سقف کارهای هم‌زمان هر مرحله است. تونل‌های اصلی ری‌استارت یا تغییر نمی‌کنند.</div></div>
<div class="card"><h3>پیشرفت اسکن</h3><div class="stats"><div class="stat">Ping موفق<span class="num ok" id="pingGood">0</span></div><div class="stat">Ping ناموفق<span class="num bad" id="pingBad">0</span></div><div class="stat">Google HTTPS موفق<span class="num ok" id="latGood">0</span></div><div class="stat">Google HTTPS ناموفق<span class="num bad" id="latBad">0</span></div></div><div class="progress"><div class="bar" id="bar"></div></div><div class="muted" id="state">هنوز اسکن شروع نشده است.</div>
<div class="section-title"><h3>مرحله اول: Ping DNS</h3><span class="tag" id="pingProgress">0 / 0</span></div><div class="tablewrap"><table><thead><tr><th>DNS</th><th>نتیجه</th><th>زمان</th><th>جزئیات</th></tr></thead><tbody id="pingRows"><tr><td colspan="4" class="muted">هنوز بررسی نشده است.</td></tr></tbody></table></div>
<div class="section-title"><h3>مرحله دوم: تست کامل تونل و HTTPS گوگل با یا بدون احراز هویت SOCKS5</h3><span class="tag" id="latProgress">0 / 0</span></div><div class="lat-tools"><button type="button" class="gray" id="sortLatencyBtn">مرتب‌سازی Latency: کم به زیاد</button><button type="button" class="gray" id="copySelectedBtn">کپی DNSهای انتخاب‌شده (۰)</button><span class="small">نتایج موفق به‌صورت پیش‌فرض بر اساس کمترین Latency نمایش داده می‌شوند؛ برای انتخاب، تیک کنار DNS را بزن.</span></div><div class="tablewrap"><table><thead><tr><th>انتخاب</th><th>DNS</th><th>اتصال HTTPS گوگل</th><th>Latency</th><th>جزئیات</th></tr></thead><tbody id="latRows"><tr><td colspan="5" class="muted">در مرحله دوم فقط DNSهایی آزمایش می‌شوند که در مرحله اول پاسخ Ping داده‌اند.</td></tr></tbody></table></div>
<div class="actions" style="justify-content:flex-start;margin-top:14px"><button type="button" class="gray" id="copyBtn">کپی DNSهای نهایی</button><button type="button" class="gray" id="copyPingBtn">کپی DNSهای Ping موفق</button></div><label>DNSهای نهایی سالم (تست کامل Google موفق)</label><textarea id="healthyList" readonly placeholder="پس از پایان اسکن DNSهای سالم اینجا نمایش داده می‌شوند." style="min-height:100px"></textarea></div></div>
<script>
let timer=null;const $=id=>document.getElementById(id);const selectedResolvers=new Set();let latencyAscending=true;function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function latencyMs(x){const m=String(x.elapsed||'').match(/[0-9.]+/);return m?Number(m[0]):Number.POSITIVE_INFINITY}
function rowsHtml(items,stage){if(!items.length)return `<tr><td colspan="${stage==='latency'?5:4}" class="muted">هنوز نتیجه‌ای وجود ندارد.</td></tr>`;let list=items;if(stage==='latency')list=[...items].sort((a,b)=>latencyAscending?latencyMs(a)-latencyMs(b):latencyMs(b)-latencyMs(a));return list.map(x=>{const pick=stage==='latency'&&x.ok?`<input class="pick resolver-pick" type="checkbox" data-resolver="${esc(x.resolver)}" ${selectedResolvers.has(x.resolver)?'checked':''} aria-label="انتخاب ${esc(x.resolver)}">`:(stage==='latency'?'—':'');return `<tr>${stage==='latency'?`<td>${pick}</td>`:''}<td class="dns">${esc(x.resolver)}</td><td class="${x.ok?'ok':'bad'}">${x.ok?'✓ '+(stage==='ping'?'پاسخ داد':stage==='latency'?'اتصال HTTPS گوگل موفق':'متصل شد'):'✕ ناموفق'}</td><td>${esc(x.elapsed||'—')}</td><td>${esc(x.detail||'')}</td></tr>`}).join('')}
function updateSelectedCount(){$('copySelectedBtn').textContent=`کپی DNSهای انتخاب‌شده (${selectedResolvers.size})`}
function render(d){const p=d.ping_results||[],l=d.latency_results||[];$('pingGood').textContent=p.filter(x=>x.ok).length;$('pingBad').textContent=p.filter(x=>!x.ok).length;$('latGood').textContent=l.filter(x=>x.ok).length;$('latBad').textContent=l.filter(x=>!x.ok).length;$('pingRows').innerHTML=rowsHtml(p,'ping');$('latRows').innerHTML=rowsHtml(l,'latency');updateSelectedCount();$('pingProgress').textContent=(d.ping_done||0)+' / '+(d.ping_total||0);$('latProgress').textContent=(d.latency_done||0)+' / '+(d.latency_total||0);let pct=d.phase==='ping'?((d.ping_total||0)?(d.ping_done||0)/d.ping_total*50:0):d.phase==='latency'?(50+((d.latency_total||0)?(d.latency_done||0)/d.latency_total*50:0)):(d.phase==='done'?100:0);$('bar').style.width=Math.round(pct)+'%';let phase=d.phase==='ping'?'مرحله اول: Ping DNSها':d.phase==='latency'?'مرحله دوم: تست کامل تونل و HTTPS گوگل':d.phase==='done'?(d.cancelled?'اسکن متوقف شد.':'اسکن دومرحله‌ای به پایان رسید.'):'هنوز اسکن شروع نشده است.';$('state').textContent=d.running?`${phase} · دامنه: ${d.domain} · Worker: ${d.workers}`:phase;$('healthyList').value=l.filter(x=>x.ok).map(x=>x.resolver).join('\n');$('startBtn').disabled=!!d.running;$('stopBtn').classList.toggle('hidden',!d.running)}
async function poll(){try{let r=await fetch('/api/dns-scan/status',{cache:'no-store'});if(!r.ok)return;let d=await r.json();render(d);if(!d.running&&timer){clearInterval(timer);timer=null}}catch(e){}}
function syncScanAuth(){const enabled=$('scanAuth').checked;$('socksUser').disabled=!enabled;$('socksPass').disabled=!enabled;$('socksUser').required=enabled;$('socksPass').required=enabled;}
$('scanAuth').addEventListener('change',syncScanAuth);syncScanAuth();
$('scanForm').addEventListener('submit',async e=>{e.preventDefault();selectedResolvers.clear();updateSelectedCount();let fd=new FormData();for(const [k,id] of Object.entries({csrf:'csrf',domain:'domain',dns_port:'dnsPort',workers:'workers',resolvers:'resolvers',cert:'cert',timeout:'timeout',socks_user:'socksUser',socks_pass:'socksPass'}))fd.append(k,$(id).value);fd.append('auth_enabled',$('scanAuth').checked?'1':'0');$('startBtn').disabled=true;try{let r=await fetch('/api/dns-scan/start',{method:'POST',body:fd});let d=await r.json();if(!r.ok){alert(d.error||'شروع اسکن ناموفق بود');$('startBtn').disabled=false;return}render(d);if(timer)clearInterval(timer);timer=setInterval(poll,800)}catch(e){alert('خطا در ارتباط با پنل');$('startBtn').disabled=false}});
$('stopBtn').addEventListener('click',async()=>{let fd=new FormData();fd.append('csrf',$('csrf').value);await fetch('/api/dns-scan/stop',{method:'POST',body:fd});poll()});$('latRows').addEventListener('change',e=>{if(!e.target.classList.contains('resolver-pick'))return;const ip=e.target.dataset.resolver;if(e.target.checked)selectedResolvers.add(ip);else selectedResolvers.delete(ip);updateSelectedCount()});$('sortLatencyBtn').addEventListener('click',()=>{latencyAscending=!latencyAscending;$('sortLatencyBtn').textContent=`مرتب‌سازی Latency: ${latencyAscending?'کم به زیاد':'زیاد به کم'}`;if(window.lastScan)render(window.lastScan)});async function copyText(v){try{await navigator.clipboard.writeText(v)}catch(e){let t=document.createElement('textarea');t.value=v;document.body.appendChild(t);t.select();document.execCommand('copy');t.remove()}}$('copyBtn').addEventListener('click',()=>copyText($('healthyList').value));$('copySelectedBtn').addEventListener('click',()=>{const values=[...selectedResolvers];if(!values.length){alert('ابتدا حداقل یک DNS را انتخاب کن.');return}copyText(values.join('\n'))});$('copyPingBtn').addEventListener('click',()=>copyText((window.lastPing||[]).filter(x=>x.ok).map(x=>x.resolver).join('\n')));const oldRender=render;render=function(d){window.lastPing=d.ping_results||[];window.lastScan=d;oldRender(d)};poll();
</script><style>
#languageSwitch{position:fixed;z-index:99999;top:14px;right:16px;border:1px solid #49658a;border-radius:10px;padding:8px 13px;background:#172b46;color:#fff;font-weight:800;cursor:pointer;box-shadow:0 5px 18px #0005}
html[lang="en"] body{direction:ltr;text-align:left}
html[lang="en"] th,html[lang="en"] td{text-align:left}
html[lang="en"] .hint{border-right:0;border-left:3px solid #3c8de8}
html[lang="en"] .domain,html[lang="en"] textarea{direction:ltr}
html[lang="en"] .timer{direction:ltr}
</style>
<script>
(()=> {
 const exact={...{"مرحله اول: Ping DNS":"Stage 1: DNS Ping","مرحله اول: Ping DNSها":"Stage 1: DNS Ping","DNSهای نهایی سالم (تست کامل Google موفق)":"Healthy DNS results (Google test passed)","Ping ناموفق":"Ping failed","Ping موفق":"Ping successful","Google HTTPS موفق":"Google HTTPS successful","Google HTTPS ناموفق":"Google HTTPS failed","تونل‌های حاضر در چرخه:":"Tunnels currently in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available"},"ورود به پنل مدیریت":"Sign in to the control panel","رمز عبور":"Password","ورود":"Sign in","مدیریت دامنه‌ها، DNS چندگانه و پایش اتصال Slipstream از روی لاگ":"Manage domains, multiple DNS resolvers, and monitor Slipstream connections from logs","اسکن DNS":"DNS Scanner","خروج":"Log out","کل تونل‌ها":"Total tunnels","متصل":"Connected","در انتظار اتصال مجدد":"Waiting to reconnect","محدوده پورت":"Port range","مدیریت DNS کلی":"Global DNS settings","ذخیره به‌عنوان DNS پیش‌فرض":"Save as default DNS","اعمال روی همه تونل‌ها":"Apply to all tunnels","افزودن دامنه":"Add domain","دامنه":"Domain","ها (هر خط یک مورد)":"(one per line)","پورت محلی (اختیاری)":"Local port (optional)","خودکار":"Automatic","گواهی PEM (اختیاری)":"PEM certificate (optional)","افزودن و اجرای تونل":"Add and start tunnel","ها به شکل گزینه‌های تکرارشونده":"resolvers as multiple entries","اجرا می‌شوند. وضعیت اتصال بر اساس پیام‌های خود Slipstream بررسی می‌شود: «connection ready»، «connection closed» و «client error».":"are used as repeated entries. Connection status is detected from Slipstream log messages: “connection ready”, “connection closed”, and “client error”.","لودبالانسر SOCKS5":"SOCKS5 Load Balancer","پورت خروجی لودبالانسر":"Load balancer listening port","وضعیت":"Status","فعال — پورت خروجی در حال سرویس‌دهی است":"Enabled — listening port is active","غیرفعال":"Disabled","فعال‌سازی لودبالانسر":"Enable load balancer","ذخیره تنظیمات":"Save settings","آدرس ورودی:":"Endpoint:","تونل‌های حاضر در چرخه:":"Backends in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available","تونل‌ها":"Tunnels","پورت محلی":"Local port","سلامت":"Health","حجم ترافیک":"Traffic","ویرایش DNS":"Edit DNS","عملیات":"Actions","تعداد خطا:":"Failures:","دریافتی:":"Received:","ارسالی:":"Sent:","مجموع:":"Total:","سرعت: —":"Speed: —","ریست حجم":"Reset traffic","ذخیره DNSها":"Save DNS","توقف دستی":"Stop manually","شروع":"Start","ری‌استارت":"Restart","لاگ":"Logs","حذف":"Delete","هنوز دامنه‌ای ثبت نشده است.":"No domains have been added yet.","منطق پایش سلامت":"Health monitoring logic","اجرای همه":"Start all","توقف همه":"Stop all","ری‌استارت همه فعال‌ها":"Restart all active","بازگشت به پنل":"Back to panel","تنظیم اسکن":"Scanner settings","دامنه Slipstream":"Slipstream domain","پورت DNS (برای همه IPها)":"DNS port (for all IPs)","تعداد اسکن هم‌زمان (Worker)":"Concurrent workers","هسته‌های CPU سرور:":"Server CPU cores:","مقدار پیشنهادی اولیه بر اساس CPU":"Initial recommended value based on CPU","مهلت تست هر DNS (ثانیه)":"Timeout per DNS (seconds)","فهرست IPهای DNS (هر خط فقط یک IP؛ محدودیت قبلی ۳۲ مورد حذف شده)":"DNS IP list (one IP per line; the previous 32-item limit has been removed)","نام کاربری SOCKS5 (برای اتصال اصلی)":"SOCKS5 username (for upstream connection)","رمز عبور SOCKS5 (برای اتصال اصلی)":"SOCKS5 password (for upstream connection)","مسیر گواهی PEM (اختیاری)":"PEM certificate path (optional)","دامنه مقصد تست":"Test destination domain","شروع اسکن دومرحله‌ای":"Start two-stage scan","توقف اسکن":"Stop scan","پیشرفت اسکن":"Scan progress","موفق":"Successful","ناموفق":"Failed","نتیجه":"Result","زمان":"Time","جزئیات":"Details","هنوز بررسی نشده است.":"Not tested yet.","مرتب‌سازی Latency: کم به زیاد":"Sort latency: low to high","کپی DNSهای نهایی":"Copy successful DNS","کپی DNSهای Ping موفق":"Copy Ping-successful DNS","انتخاب":"Select","اتصال HTTPS گوگل":"Google HTTPS connection","هنوز نتیجه‌ای وجود ندارد.":"No results yet.","پاسخ داد":"Responded","متصل شد":"Connected","مرحله ۱:":"Stage 1:","مرحله ۲:":"Stage 2:","مرحله اول: Ping DNSها":"Stage 1: Ping DNS resolvers","مرحله دوم: تست کامل تونل و HTTPS گوگل با احراز هویت SOCKS5":"Stage 2: Full tunnel and Google HTTPS test with SOCKS5 authentication","یک‌بار Ping از تمام IPهای DNS گرفته می‌شود.":"All DNS IPs are pinged once.","هنوز اسکن شروع نشده است.":"Scan has not started yet.","اسکن متوقف شد.":"Scan stopped.","اسکن دومرحله‌ای به پایان رسید.":"Two-stage scan completed.","ابتدا حداقل یک DNS را انتخاب کن.":"Select at least one DNS first.","شروع اسکن ناموفق بود":"Failed to start scan","خطا در ارتباط با پنل":"Panel connection error"};
 const fragments={...{"تونل‌های حاضر در چرخه:":"Tunnels currently in rotation:","هیچ تونل سالمی موجود نیست":"No healthy tunnels available"},
   ...{"🌐 مدیریت DNS کلی":"🌐 Global DNS Settings","＋ افزودن دامنه":"＋ Add Domain","DNS Resolverهای عمومی (هر خط یک مورد، فرمت IP:PORT)":"Public DNS resolvers (one per line, IP:PORT format)","DNS Resolverهای (هر خط یک مورد)":"DNS resolvers (one per line)","DNS Resolverها (هر خط یک مورد)":"DNS resolvers (one per line)","⚖ لودبالانسر SOCKS5":"⚖ SOCKS5 Load Balancer","🔎 اسکن DNS برای Slipstream":"🔎 DNS Scanner for Slipstream","هسته‌های CPU سرور:":"Server CPU cores:","مقدار پیشنهادی اولیه بر اساس CPU":"Initial recommended value based on CPU"},"ذخیره پیش‌فرض فقط روی دامنه‌هایی که از این به بعد اضافه می‌کنی اثر دارد.":"Saving the default only affects domains added from now on.","«اعمال روی همه» DNS تمام تونل‌های فعلی را جایگزین می‌کند و تونل‌های فعال را یکی‌یکی ری‌استارت می‌کند.":"“Apply to all” replaces DNS settings on all existing tunnels and restarts active tunnels one by one.","برای تنظیم متفاوت هر تونل، از بخش ویرایش DNS همان ردیف استفاده کن.":"To use different DNS settings per tunnel, use Edit DNS in that tunnel’s row.","تمام تونل‌های ثبت‌شده، حتی موارد متوقف‌شده، اجرا شوند؟":"Start all registered tunnels, including stopped ones?","تمام تونل‌ها متوقف شوند؟ اتصال کاربران همه تونل‌ها قطع خواهد شد.":"Stop all tunnels? All tunnel users will be disconnected.","تمام تونل‌های فعال ری‌استارت شوند؟ اتصال کاربران این تونل‌ها موقتاً قطع می‌شود.":"Restart all active tunnels? Users will be temporarily disconnected.","هر اتصال جدید به روش Round Robin به یکی از تونل‌های سالم و فعال متصل می‌شود.":"Each new connection is assigned to a healthy, active tunnel using round-robin.","تونل‌های ناسالم یا غیرقابل‌دسترسی از چرخه خارج می‌شوند و پس از ۵ دقیقه، در صورت سالم‌بودن، دوباره قابل انتخاب خواهند بود.":"Unhealthy or unreachable tunnels are removed from rotation and may rejoin after 5 minutes if healthy.","احراز هویت SOCKS همانند تونل مقصد عبور داده می‌شود؛ این بخش دست‌دهی SOCKS5 را تغییر نمی‌دهد.":"SOCKS authentication is passed through to the destination tunnel; this does not alter the SOCKS5 handshake.","حجم و سرعت بر اساس حسابداری IP اختصاصی systemd برای هر سرویس است.":"Traffic volume and speed use systemd per-service IP accounting.","سرعت با نمونه‌گیری هر ۱۰ ثانیه محاسبه می‌شود.":"Speed is calculated using samples taken every 10 seconds.","هر ۱۰ ثانیه لاگ اختصاصی هر سرویس بررسی می‌شود.":"Each service’s dedicated log is checked every 10 seconds.","پیام «connection closed» یا «client error» یک مهلت بازیابی ۳۰ ثانیه‌ای ایجاد می‌کند؛":"A “connection closed” or “client error” message starts a 30-second recovery window.","اگر در این مدت «connection ready» دیده شود، خطا رفع‌شده تلقی می‌شود.":"If “connection ready” appears during this period, the error is considered resolved.","در غیر این صورت، یا در صورت خروج پردازش/خطای «address already in use»، همان تونل متوقف و پس از ۵ دقیقه دوباره اجرا می‌شود.":"Otherwise, or if the process exits or “address already in use” occurs, the tunnel is stopped and restarted after 5 minutes.","این منطق مطابق اسکریپت مدیریت ارسالی شماست و به پاسخ SOCKS5 وابسته نیست.":"This follows the management script logic and does not depend on a SOCKS5 response.","دو مرحله: Ping اطلاع‌رسانی DNSها و تست کامل SOCKS5 احراز هویت‌شده از طریق Slipstream تا Google":"Two stages: DNS ping checks, then a full authenticated SOCKS5 test through Slipstream to Google.","فقط IPهایی که در مرحله اول Ping موفق داشته‌اند وارد تست کامل مرحله دوم می‌شوند؛":"Every entered DNS is fully tested regardless of its ping result.","برای هرکدام یک Slipstream موقت اجرا می‌شود و پس از آماده‌شدن تونل، اسکنر مستقیماً به Listener محلی وصل می‌شود،":"A temporary Slipstream client is started for each DNS. Once the tunnel is ready, the scanner connects directly to its local listener,","روش Username/Password را در دست‌دهی SOCKS5 مذاکره می‌کند":"negotiates the SOCKS5 Username/Password authentication method","و همان نام کاربری و رمز را از داخل تونل برای SOCKS5 سمت سرور می‌فرستد؛ سپس درخواست HTTPS به":"and sends the same credentials through the tunnel to the server-side SOCKS5 proxy; it then sends an HTTPS request to","را عبور می‌دهد. پاسخ TLS معتبر و HTTP 204 از":"A valid TLS response and HTTP 204 from","لازم است تا DNS سالم اعلام شود.":"are required for a DNS resolver to be marked healthy.","نتیجه Ping تعیین می‌کند کدام IP به مرحله دوم راه پیدا کند؛":"The ping result determines which IPs are eligible for stage two;","IPهایی که Ping ناموفق دارند، در مرحله دوم کاملاً رد می‌شوند و هیچ تست Slipstream یا HTTPS روی آن‌ها اجرا نمی‌شود.":"IPs that fail ping are skipped completely in stage two; no temporary Slipstream or HTTPS test is run for them.","اعتبارنامه‌ها ذخیره نمی‌شوند و فقط در حافظه همان اسکن استفاده می‌شوند.":"Credentials are not stored and are used only in memory during the scan.","Latency زمان کامل تا پاسخ Google است.":"Latency measures the full time until Google responds.","تعداد Workerها سقف کارهای هم‌زمان هر مرحله است.":"Worker count sets the maximum number of concurrent tasks in each stage.","تونل‌های اصلی ری‌استارت یا تغییر نمی‌کنند.":"The main tunnels are not restarted or modified.","نتایج موفق به‌صورت پیش‌فرض بر اساس کمترین Latency نمایش داده می‌شوند؛ برای انتخاب، تیک کنار DNS را بزن.":"Successful results are sorted by lowest latency by default; tick the checkbox beside a DNS to select it.","در مرحله دوم فقط DNSهایی آزمایش می‌شوند که در مرحله اول پاسخ Ping داده‌اند.":"All entered DNS resolvers are tested regardless of ping results.","پس از پایان اسکن DNSهای سالم اینجا نمایش داده می‌شوند.":"Healthy DNS resolvers will appear here after the scan completes."};
 const keys=Object.keys(fragments).sort((a,b)=>b.length-a.length);
 const originals=new WeakMap(), attrOriginals=new WeakMap();
 let lang=localStorage.getItem('slipstream-panel-language')||'fa';
 function translate(s){
   if(Object.prototype.hasOwnProperty.call(exact,s.trim()))return s.replace(s.trim(),exact[s.trim()]);
   let out=s;
   for(const k of keys)if(out.includes(k))out=out.split(k).join(fragments[k]);
   return out;
 }
 function walk(root,fn){
   const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,{
     acceptNode(n){const p=n.parentElement;if(!p||/^(SCRIPT|STYLE|NOSCRIPT|TEXTAREA|INPUT|PRE|CODE)$/.test(p.tagName))return NodeFilter.FILTER_REJECT;return NodeFilter.FILTER_ACCEPT;}
   });
   let n;while(n=walker.nextNode())fn(n);
 }
 function renderText(n){
   if(!originals.has(n))originals.set(n,n.nodeValue);
   const base=originals.get(n);
   n.nodeValue=lang==='en'?translate(base):base;
 }
 function renderAttrs(root){
   const nodes=[root,...root.querySelectorAll('*')];
   for(const el of nodes){
     if(!el||!el.getAttribute)continue;
     let saved=attrOriginals.get(el);if(!saved){saved={};attrOriginals.set(el,saved);}
     for(const a of ['placeholder','title','aria-label']){
       if(!el.hasAttribute(a)&&!(a in saved))continue;
       if(!(a in saved))saved[a]=el.getAttribute(a);
       if(saved[a]!==null)el.setAttribute(a,lang==='en'?translate(saved[a]):saved[a]);
     }
   }
 }
 function render(root=document.body){
   walk(root,renderText);
   renderAttrs(root);
   document.documentElement.lang=lang;document.documentElement.dir=lang==='en'?'ltr':'rtl';
   const b=document.getElementById('languageSwitch');if(b)b.textContent=lang==='en'?'🇮🇷 فارسی':'🇬🇧 English';
 }
 const button=document.createElement('button');button.id='languageSwitch';button.type='button';
 button.addEventListener('click',()=>{
   lang=lang==='en'?'fa':'en';localStorage.setItem('slipstream-panel-language',lang);
   observer.disconnect();render();observer.observe(document.body,{childList:true,subtree:true});
 });
 document.body.appendChild(button);
 const observer=new MutationObserver(records=>{
   observer.disconnect();
   for(const rec of records){
     if(rec.type==='characterData')renderText(rec.target);
     else rec.addedNodes.forEach(n=>{if(n.nodeType===Node.TEXT_NODE)renderText(n);else if(n.nodeType===Node.ELEMENT_NODE){walk(n,renderText);renderAttrs(n);}});
   }
   observer.takeRecords();observer.observe(document.body,{childList:true,subtree:true});
 });
 render();observer.observe(document.body,{childList:true,subtree:true});
})();
</script></body></html>''' 

def _dns_scan_snapshot():
    keys=('running','cancel','domain','phase','workers','ping_total','ping_done','latency_total','latency_done','ping_results','latency_results','started_at')
    with DNS_SCAN_LOCK:
        return {k:([dict(x) for x in DNS_SCAN_STATE[k]] if k in ('ping_results','latency_results') else DNS_SCAN_STATE[k]) for k in keys} | {'cancelled':DNS_SCAN_STATE['cancel']}

def _resolver_host(resolver):
    host=resolver.rsplit(':',1)[0]
    if host.startswith('[') and host.endswith(']'):host=host[1:-1]
    return str(ipaddress.ip_address(host))

def _dns_scan_ping(resolver, timeout_sec=2):
    started=time.monotonic()
    try:
        host=_resolver_host(resolver);addr=ipaddress.ip_address(host);ping=shutil.which('ping')
        if not ping:return False,'ابزار ping نصب نیست (بسته iputils-ping)',time.monotonic()-started
        args=[ping,'-n','-c','1','-W',str(timeout_sec)]
        if addr.version==6:args.insert(1,'-6')
        args.append(host);z=subprocess.run(args,capture_output=True,text=True,timeout=timeout_sec+1)
        elapsed=time.monotonic()-started
        if z.returncode==0:return True,'پاسخ ICMP دریافت شد',elapsed
        detail=' '.join((z.stderr or z.stdout or '').strip().split())[-180:] or 'پاسخی دریافت نشد یا ICMP مسدود است'
        return False,detail,elapsed
    except Exception as e:return False,f'{type(e).__name__}: {e}',(time.monotonic()-started)*1000

def _recv_exact(sock,n):
    data=b''
    while len(data)<n:
        chunk=sock.recv(n-len(data))
        if not chunk:raise ConnectionError('ارتباط SOCKS پیش از تکمیل پاسخ بسته شد')
        data+=chunk
    return data

def _socks5_reply(sock):
    head=_recv_exact(sock,4);atyp=head[3]
    if atyp==1:tail=_recv_exact(sock,6)
    elif atyp==4:tail=_recv_exact(sock,18)
    elif atyp==3:tail=_recv_exact(sock,1);tail+=_recv_exact(sock,tail[0]+2)
    else:raise ValueError('نوع آدرس SOCKS نامعتبر است')
    return head+tail

def _dns_scan_latency(target_domain,upstream_port,username,password,timeout_sec,auth_enabled=True):
    """Send a real RFC1929 SOCKS5 handshake through the Slipstream TCP tunnel.

    The selected authentication mode and credentials are sent through Slipstream to the SOCKS5 service on the far side.
    """
    started=time.monotonic();raw=None;tls_sock=None
    try:
        raw=socket.create_connection((LOCAL_HOST,upstream_port),timeout=timeout_sec)
        raw.settimeout(timeout_sec)
        # Negotiate username/password directly with the SOCKS5 peer through
        # Slipstream. Do not terminate or strip the authentication locally.
        raw.sendall(b'\x05\x01'+(b'\x02' if auth_enabled else b'\x00'))
        method=_recv_exact(raw,2)
        expected=b'\x02' if auth_enabled else b'\x00'
        if method!=b'\x05'+expected:
            if method==b'\x05\xff':
                raise PermissionError('سرور SOCKS5 روش احراز هویت را نپذیرفت')
            if method==b'\x05\x00':
                raise PermissionError('سرور SOCKS5 احراز هویت Username/Password را درخواست نکرد؛ پاسخ no-auth دریافت شد')
            raise ConnectionError(f'پاسخ نامعتبر در مذاکره SOCKS5: {method.hex()}')
        if auth_enabled:
            ub=username.encode('utf-8');pb=password.encode('utf-8')
            if not 1<=len(ub)<=255 or not 1<=len(pb)<=255:raise ValueError('طول نام کاربری و رمز SOCKS5 باید بین ۱ تا ۲۵۵ بایت باشد')
            raw.sendall(b'\x01'+bytes([len(ub)])+ub+bytes([len(pb)])+pb)
            auth_reply=_recv_exact(raw,2)
            if auth_reply!=b'\x01\x00':raise PermissionError('احراز هویت SOCKS5 در سمت سرور ناموفق بود')
        host=target_domain.encode('idna')
        if not 1<=len(host)<=255:raise ValueError('دامنه مقصد معتبر نیست')
        raw.sendall(b'\x05\x01\x00\x03'+bytes([len(host)])+host+(443).to_bytes(2,'big'))
        reply=_socks5_reply(raw)
        if reply[1]!=0:
            codes={1:'خطای عمومی',2:'اتصال غیرمجاز',3:'شبکه در دسترس نیست',4:'میزبان در دسترس نیست',5:'اتصال رد شد',6:'TTL منقضی شد',7:'فرمان پشتیبانی نمی‌شود',8:'نوع آدرس پشتیبانی نمی‌شود'}
            raise ConnectionError('SOCKS CONNECT به Google ناموفق: '+codes.get(reply[1],f'کد {reply[1]}'))
        context=ssl.create_default_context()
        tls_sock=context.wrap_socket(raw,server_hostname=target_domain)
        raw=None
        tls_sock.settimeout(timeout_sec)
        request=(f'GET /generate_204 HTTP/1.1\r\nHost: {target_domain}\r\nUser-Agent: Slipstream-DNS-Scanner/1.0\r\nAccept: */*\r\nConnection: close\r\n\r\n').encode('ascii')
        tls_sock.sendall(request)
        response=b''
        while b'\r\n\r\n' not in response and len(response)<16384:
            chunk=tls_sock.recv(2048)
            if not chunk:break
            response+=chunk
        if b'\r\n\r\n' not in response:raise ConnectionError('پاسخ HTTP گوگل ناقص یا خالی بود')
        status=response.split(b'\r\n',1)[0].decode('ascii','replace')
        elapsed=(time.monotonic()-started)*1000
        if not re.match(r'^HTTP/\d(?:\.\d)? 204(?:\s|$)',status):
            raise ConnectionError(f'پاسخ مورد انتظار Google 204 نبود: {status}')
        return True,('احراز هویت Username/Password در SOCKS5 سمت سرور موفق' if auth_enabled else 'اتصال SOCKS5 بدون احراز هویت موفق')+'؛ TLS معتبر و پاسخ HTTP 204 از Google دریافت شد',elapsed
    except Exception as e:
        return False,f'{type(e).__name__}: {e}',(time.monotonic()-started)*1000
    finally:
        if tls_sock:
            try:tls_sock.close()
            except Exception:pass
        if raw:
            try:raw.close()
            except Exception:pass

def _run_parallel(items,workers,fn,append_key,done_key):
    if not items:return
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers,thread_name_prefix='dns-scan') as pool:
        futures={pool.submit(fn,item):item for item in items}
        for future in concurrent.futures.as_completed(futures):
            with DNS_SCAN_LOCK:
                if DNS_SCAN_STATE['cancel']:
                    for f in futures:f.cancel()
                    break
            item=futures[future]
            try:ok,detail,elapsed=future.result()
            except Exception as e:ok,detail,elapsed=False,f'{type(e).__name__}: {e}',0.0
            with DNS_SCAN_LOCK:
                DNS_SCAN_STATE[append_key].append({'resolver':item,'ok':ok,'detail':detail,'elapsed':f'{elapsed:.1f}ms' if append_key=='latency_results' else f'{elapsed:.2f}s'})
                DNS_SCAN_STATE[done_key]+=1

def _dns_scan_worker(domain,resolvers,cert,timeout_sec,workers,username,password,auth_enabled):
    try:
        with DNS_SCAN_LOCK:DNS_SCAN_STATE['phase']='ping'
        _run_parallel(resolvers,workers,lambda r:_dns_scan_ping(r,2),'ping_results','ping_done')
        with DNS_SCAN_LOCK:
            # Stage 2 must only test resolvers that successfully replied to
            # the stage-1 ICMP ping. Failed or timed-out ping targets are excluded.
            ping_success={item['resolver'] for item in DNS_SCAN_STATE['ping_results'] if item.get('ok')}
            candidates=[resolver for resolver in resolvers if resolver in ping_success]
            DNS_SCAN_STATE['latency_total']=len(candidates)
            if not DNS_SCAN_STATE['cancel'] and candidates:DNS_SCAN_STATE['phase']='latency'
        if not DNS_SCAN_STATE['cancel'] and candidates:
            # Each candidate gets one temporary Slipstream client and one
            # end-to-end authenticated SOCKS5 -> Google HTTPS test.
            def full_latency(resolver):
                return _dns_scan_probe_and_latency(domain,resolver,cert,timeout_sec,username,password,auth_enabled)
            _run_parallel(candidates,workers,full_latency,'latency_results','latency_done')
    except Exception as e:
        with DNS_SCAN_LOCK:DNS_SCAN_STATE['latency_results'].append({'resolver':'—','ok':False,'detail':'خطای اسکن: '+str(e),'elapsed':'—'})
    finally:
        with DNS_SCAN_LOCK:DNS_SCAN_STATE['running']=False;DNS_SCAN_STATE['phase']='done'

def _dns_scan_probe_and_latency(domain,resolver,cert,timeout_sec,username,password,auth_enabled):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:sock.bind((LOCAL_HOST,0));local_port=sock.getsockname()[1]
    args=[BIN,'--domain',domain,'--resolver',resolver,'--tcp-listen-host',LOCAL_HOST,'--tcp-listen-port',str(local_port)]
    if cert:args+=['--cert',cert]
    try:u=pwd.getpwnam('slipstream')
    except KeyError:return False,'کاربر سیستم slipstream پیدا نشد',0.0
    def demote():os.initgroups(u.pw_name,u.pw_gid);os.setgid(u.pw_gid);os.setuid(u.pw_uid)
    proc=None;sel=None;started=time.monotonic();output=''
    try:
        proc=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,bufsize=0,preexec_fn=demote)
        import selectors
        sel=selectors.DefaultSelector();sel.register(proc.stdout,selectors.EVENT_READ);deadline=started+timeout_sec;ready=False
        while time.monotonic()<deadline:
            with DNS_SCAN_LOCK:
                if DNS_SCAN_STATE['cancel']:return False,'اسکن متوقف شد',(time.monotonic()-started)*1000
            if proc.poll() is not None:break
            for key,_ in sel.select(timeout=.2):
                chunk=os.read(key.fd,4096)
                if chunk:
                    output+=chunk.decode('utf-8','replace')
                    if 'connection ready' in output.lower():ready=True;break
            if ready:break
        if not ready:return False,'Slipstream در مهلت مقرر آماده نشد: '+' '.join(output.split())[-160:],(time.monotonic()-started)*1000
        ok,detail,latency=_dns_scan_latency(DNS_SCAN_TEST_HOST,local_port,username,password,timeout_sec,auth_enabled)
        return ok,detail,latency
    except Exception as e:return False,f'{type(e).__name__}: {e}',(time.monotonic()-started)*1000
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=1)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=1)
        if sel:
            try:sel.close()
            except Exception:pass
        if proc and proc.stdout:
            try:proc.stdout.close()
            except Exception:pass

@app.route('/dns-scan')
@require_login
def dns_scan_page():
    cpu=os.cpu_count() or 1
    return render_template_string(DNS_SCAN_HTML,csrf=csrf_token(),global_resolvers='1.1.1.1\n8.8.8.8',cpu_count=cpu,default_workers=min(8,max(1,cpu)))

@app.post('/api/dns-scan/start')
@require_login
def dns_scan_start():
    check_csrf();domain=request.form.get('domain','').strip().lower().rstrip('.');cert=request.form.get('cert','').strip()
    username=request.form.get('socks_user','');password=request.form.get('socks_pass','');auth_enabled=request.form.get('auth_enabled')=='1'
    try:
        dns_port=int(request.form.get('dns_port','53'));resolvers=parse_scan_resolvers(request.form.get('resolvers',''),dns_port)
        timeout_sec=int(request.form.get('timeout','12'));workers=int(request.form.get('workers','1'))
    except (ValueError,TypeError) as e:return jsonify(error=str(e) or 'تنظیمات اسکن نامعتبر است.'),400
    if auth_enabled and (not username or not password or len(username.encode('utf-8'))>255 or len(password.encode('utf-8'))>255):return jsonify(error='با فعال بودن احراز هویت، نام کاربری و رمز SOCKS5 الزامی و حداکثر ۲۵۵ بایت هستند.'),400
    if not valid_domain(domain):return jsonify(error='دامنه معتبر نیست.'),400
    if not 5<=timeout_sec<=60:return jsonify(error='مهلت تست باید بین ۵ تا ۶۰ ثانیه باشد.'),400
    if not 1<=workers<=32:return jsonify(error='تعداد Worker باید بین ۱ تا ۳۲ باشد.'),400
    if cert and (not cert.startswith('/') or not os.path.isfile(cert)):return jsonify(error='مسیر گواهی PEM معتبر نیست.'),400
    if not os.path.isfile(BIN) or not os.access(BIN,os.X_OK):return jsonify(error='فایل اجرایی slipstream-client در دسترس نیست.'),500
    with DNS_SCAN_LOCK:
        if DNS_SCAN_STATE['running']:return jsonify(error='یک اسکن دیگر در حال اجراست.'),409
        DNS_SCAN_STATE.update({'running':True,'cancel':False,'domain':domain,'phase':'ping','workers':workers,'ping_total':len(resolvers),'ping_done':0,'latency_total':0,'latency_done':0,'ping_results':[],'latency_results':[],'started_at':time.time()})
    threading.Thread(target=_dns_scan_worker,args=(domain,resolvers,cert,timeout_sec,workers,username,password,auth_enabled),daemon=True,name='dns-resolver-scan').start()
    return jsonify(_dns_scan_snapshot())

@app.route('/api/dns-scan/status')
@require_login
def dns_scan_status():return jsonify(_dns_scan_snapshot())

@app.post('/api/dns-scan/stop')
@require_login
def dns_scan_stop():
    check_csrf()
    with DNS_SCAN_LOCK:DNS_SCAN_STATE['cancel']=True
    return jsonify(_dns_scan_snapshot())

@app.route('/')
@require_login
def index():
    ts=tunnels();return render_template_string(HTML,logged=True,tunnels=ts,healthy=sum(x['health_state']=='connected' for x in ts),cooling=sum(x['health_state']=='cooldown' for x in ts),pmin=PMIN,pmax=PMAX,csrf=csrf_token(),lb_port=int(get_setting('lb_port',str(LB_DEFAULT_PORT))),lb_enabled=get_setting('lb_enabled','1')=='1',lb_upstream_username=get_setting('lb_upstream_username',''),lb_upstream_password=get_setting('lb_upstream_password',''),lb_strategy=get_setting('lb_strategy','rr'),tg_token_set=bool(get_setting('tg_token','')),tg_chat=get_setting('tg_chat',''),lb_backends=lb_backends(),global_resolvers=get_setting('global_resolvers','1.1.1.1:53'))
@app.post('/dns/global')
@require_login
def dns_global():
    check_csrf()
    try:
        dns=parse_resolvers(request.form.get('resolvers',''))
    except ValueError as e:
        flash(str(e));return redirect('/')
    value='\n'.join(dns)
    set_settings(global_resolvers=value)
    mode=request.form.get('mode','save')
    if mode!='apply':
        flash('DNS پیش‌فرض ذخیره شد؛ برای دامنه‌های جدید استفاده می‌شود. DNS تونل‌های فعلی تغییر نکرد.')
        return redirect('/')
    c=db();rows=c.execute('SELECT * FROM tunnels ORDER BY port').fetchall();c.close()
    updated=0;restarted=0;failed=[]
    try:
        # Rewrite all unit files first, then persist the new values and reload once.
        for row in rows:
            fresh=dict(row)
            fresh['resolver']=value
            make_unit(fresh,reload_systemd=False)
        for row in rows:
            update(int(row['id']),resolver=value)
            updated+=1
        ctl('daemon-reload')
        # Restart active tunnels one at a time to avoid a simultaneous outage.
        for row in rows:
            i=int(row['id'])
            if not row['enabled']:
                continue
            reset_log_cursor(row)
            z=ctl('restart',unit(i))
            if z.returncode==0:
                update(i,health_state='recovering',retry_at=None,last_started=time.time(),last_error='')
                restarted+=1
            else:
                err=(z.stderr or z.stdout).strip() or 'systemd restart failed'
                update(i,health_state='cooldown',retry_at=time.time()+COOLDOWN,last_error=err,last_down=time.time(),failure_count=(row['failure_count'] or 0)+1)
                failed.append(str(i))
        msg=f'DNS روی {updated} تونل اعمال شد؛ {restarted} تونل فعال به‌ترتیب ری‌استارت شد.'
        if failed:msg+=' ری‌استارت ناموفق برای شناسه: '+', '.join(failed)
        flash(msg)
    except Exception as e:
        flash(f'اعمال DNS کامل نشد: {e}. تنظیمات ذخیره‌شده‌اند؛ وضعیت تونل‌ها را بررسی کن.')
    return redirect('/')
@app.post('/lb/settings')
@require_login
def lb_settings():
    check_csrf()
    try: port=int(request.form.get('lb_port',''))
    except ValueError: flash('پورت لودبالانسر معتبر نیست.'); return redirect('/')
    if not 1<=port<=65535: flash('پورت باید بین 1 تا 65535 باشد.'); return redirect('/')
    c=db()
    used={int(x['port']) for x in c.execute('SELECT port FROM tunnels')}
    c.close()
    if port in used or port==PANEL_PORT:
        flash('این پورت توسط پنل یا یکی از تونل‌ها استفاده می‌شود.')
        return redirect('/')
    lb_username=request.form.get('lb_upstream_username','').strip()
    lb_password=request.form.get('lb_upstream_password','')
    if not lb_password:
        lb_password=get_setting('lb_upstream_password','') or ''
    if len(lb_username.encode('utf-8'))>255 or len(lb_password.encode('utf-8'))>255 or bool(lb_username)!=bool(lb_password):
        flash('نام کاربری و رمز SOCKS5 مقصد لودبالانسر باید هر دو وارد شوند و حداکثر ۲۵۵ بایت باشند.')
        return redirect('/')
    strategy=request.form.get('lb_strategy','rr')
    if strategy not in ('rr','least'): strategy='rr'
    tg_token=request.form.get('tg_token','').strip() or get_setting('tg_token','') or ''
    tg_chat=request.form.get('tg_chat','').strip()
    set_settings(lb_port=port,lb_enabled='1' if request.form.get('lb_enabled')=='1' else '0',lb_upstream_username=lb_username,lb_upstream_password=lb_password,lb_upstream_auth_disabled='0',lb_strategy=strategy,tg_token=tg_token,tg_chat=tg_chat)
    flash('تنظیمات لودبالانسر ذخیره شد.')
    return redirect('/')

@app.post('/lb/clear-upstream')
@require_login
def lb_clear_upstream():
    check_csrf()
    set_settings(lb_upstream_username='',lb_upstream_password='',lb_upstream_auth_disabled='1')
    flash('نام کاربری و رمز SOCKS5 مقصد پیش‌فرض لودبالانسر حذف و احراز هویت مقصد برای تونل‌های فاقد اعتبارنامه اختصاصی غیرفعال شد.')
    return redirect('/')

@app.route('/api/status')
@require_login
def api():
    # This endpoint must never wait for the traffic sampler's lock or call db(),
    # because db() performs schema/setting writes on every connection.
    # Use a short, read-only SQLite connection for the small health snapshot.
    c=sqlite3.connect('file:'+DB+'?mode=ro',uri=True,timeout=2)
    c.row_factory=sqlite3.Row
    try:
        rows=c.execute('SELECT id,enabled,health_state,retry_at,last_error,failure_count FROM tunnels ORDER BY port').fetchall()
    finally:
        c.close()
    defaults={'ready':False,'rx':0,'tx':0,'rx_rate':0,'tx_rate':0}
    labels={'connected':'● متصل','cooldown':'● قطع موقت','recovering':'● در حال اتصال','manual':'● توقف دستی'}
    details={'connected':'پیام connection ready دریافت شده','cooldown':'اتصال مجدد خودکار','recovering':'در حال بررسی اتصال','manual':'توقف توسط مدیر'}
    out=[]
    for t in rows:
        # The health state is read from SQLite; traffic counters are an independent best-effort snapshot.
        st=dict(TRAFFIC_CACHE.get(int(t['id']),defaults))
        state=t['health_state']
        out.append({'id':t['id'],'active':bool(t['enabled']),'enabled':bool(t['enabled']),
                    'healthy':state=='connected','state':state,'status_text':labels.get(state,'● قطع شده'),
                    'status_detail':details.get(state,'سرویس قطع است'),
                    'retry_at':t['retry_at'],'last_error':t['last_error'],'failure_count':t['failure_count'],
                    'traffic_ready':st['ready'],'rx':st['rx'],'tx':st['tx'],'rx_rate':st['rx_rate'],'tx_rate':st['tx_rate']})
    response=jsonify(tunnels=out)
    response.headers['Cache-Control']='no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma']='no-cache'
    response.headers['Expires']='0'
    return response

@app.post('/traffic/reset/<int:i>')
@require_login
def traffic_reset(i):
    check_csrf()
    sample_traffic(force=True)
    c=db()
    exists=c.execute('SELECT 1 FROM tunnels WHERE id=?',(i,)).fetchone()
    if not exists:
        c.close();abort(404)
    c.execute('''INSERT INTO traffic_stats(tunnel_id,rx_total,tx_total,last_rx,last_tx,last_sample,rx_rate,tx_rate)
                 VALUES(?,0,0,0,0,NULL,0,0)
                 ON CONFLICT(tunnel_id) DO UPDATE SET rx_total=0,tx_total=0,rx_rate=0,tx_rate=0''',(i,))
    c.commit();c.close()
    with TRAFFIC_LOCK:
        TRAFFIC_CACHE.pop(i,None)
        TRAFFIC_CACHE.pop('_sampled_at',None)
    flash('آمار حجم نمایشی این تونل صفر شد؛ اتصال و سرویس تغییری نکرد.')
    return redirect('/')

@app.route('/login',methods=['GET','POST'])
def login():
    if request.method=='POST':
        check_csrf()
        if hmac.compare_digest(request.form.get('password','').encode('utf-8'),PASSWORD.encode('utf-8')):
            session.clear();session['logged']=True;session['csrf']=secrets.token_urlsafe(24);return redirect('/')
        flash('رمز اشتباه است.')
    return render_template_string(HTML,logged=False,csrf=csrf_token())
@app.route('/logout')
def logout():session.clear();return redirect('/login')

@app.post('/add')
@require_login
def add():
    check_csrf();domain=request.form.get('domain','').strip().lower().rstrip('.');cert=request.form.get('cert','').strip();p=request.form.get('port','').strip()
    upstream_username=request.form.get('upstream_username','').strip();upstream_password=request.form.get('upstream_password','')
    if len(upstream_username.encode('utf-8'))>255 or len(upstream_password.encode('utf-8'))>255 or bool(upstream_username)!=bool(upstream_password):flash('نام کاربری و رمز SOCKS5 مقصد باید هر دو وارد شوند و حداکثر ۲۵۵ بایت باشند.');return redirect('/')
    try:dns=parse_resolvers(request.form.get('resolvers','') or get_setting('global_resolvers','1.1.1.1:53'))
    except ValueError as e:flash(str(e));return redirect('/')
    if not valid_domain(domain):flash('دامنه معتبر نیست.');return redirect('/')
    if cert and (not cert.startswith('/') or not os.path.isfile(cert)):flash('فایل گواهی معتبر نیست.');return redirect('/')
    c=db()
    if c.execute('SELECT 1 FROM tunnels WHERE domain=?',(domain,)).fetchone():c.close();flash('دامنه تکراری است.');return redirect('/')
    used={x[0] for x in c.execute('SELECT port FROM tunnels')}
    if p:
        try:port=int(p)
        except:port=-1
        if port<PMIN or port>PMAX or port in used:c.close();flash('پورت نامعتبر یا تکراری است.');return redirect('/')
    else:
        port=next((x for x in range(PMIN,PMAX+1) if x not in used),None)
        if port is None:c.close();flash('پورت آزاد موجود نیست.');return redirect('/')
    cur=c.execute('INSERT INTO tunnels(domain,resolver,port,cert,enabled,health_state,last_started,upstream_username,upstream_password) VALUES(?,?,?,?,1,?,?,?,?)',(domain,'\n'.join(dns),port,cert,'recovering',time.time(),upstream_username,upstream_password))
    c.commit();i=cur.lastrowid;r=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    try:
        make_unit(r);reset_log_cursor(r);z=ctl('enable','--now',unit(i))
        now=time.time()
        if z.returncode==0:
            update(i,enabled=1,health_state='recovering',retry_at=None,last_started=now,last_check=now,last_error='')
            flash(f'دامنه ثبت شد؛ پورت {port}؛ در حال بررسی اتصال')
        else:
            err=(z.stderr or z.stdout).strip() or 'systemd نتوانست سرویس را اجرا کند.'
            update(i,enabled=1,health_state='cooldown',retry_at=now+COOLDOWN,last_started=now,last_down=now,last_error=err,failure_count=1)
            flash('دامنه ثبت شد ولی اجرا ناموفق بود: '+err)
    except Exception as e:flash('خطا: '+str(e))
    return redirect('/')
@app.post('/add/bulk')
@require_login
def add_bulk():
    check_csrf()
    raw_domains=request.form.get('domains','')
    domains=[]
    for line in raw_domains.replace(',','\n').splitlines():
        domain=line.strip().lower().rstrip('.')
        if domain and domain not in domains:
            domains.append(domain)
    if not domains:
        flash('حداقل یک دامنه وارد کن.')
        return redirect('/')
    if len(domains)>500:
        flash('در هر بار حداکثر ۵۰۰ دامنه مجاز است.')
        return redirect('/')
    invalid=[d for d in domains if not valid_domain(d)]
    if invalid:
        flash('دامنه نامعتبر: '+', '.join(invalid[:10])+(' و موارد بیشتر' if len(invalid)>10 else ''))
        return redirect('/')
    cert=request.form.get('cert','').strip()
    if cert and (not cert.startswith('/') or not os.path.isfile(cert)):
        flash('فایل گواهی معتبر نیست.')
        return redirect('/')
    upstream_username=request.form.get('upstream_username','').strip();upstream_password=request.form.get('upstream_password','')
    if len(upstream_username.encode('utf-8'))>255 or len(upstream_password.encode('utf-8'))>255 or bool(upstream_username)!=bool(upstream_password):
        flash('نام کاربری و رمز SOCKS5 مقصد باید هر دو وارد شوند و حداکثر ۲۵۵ بایت باشند.')
        return redirect('/')
    try:
        dns=parse_resolvers(request.form.get('resolvers','') or get_setting('global_resolvers','1.1.1.1:53'))
    except ValueError as e:
        flash(str(e))
        return redirect('/')
    c=db()
    existing={x[0] for x in c.execute('SELECT domain FROM tunnels')}
    duplicates=[d for d in domains if d in existing]
    if duplicates:
        c.close()
        flash('این دامنه‌ها از قبل ثبت شده‌اند: '+', '.join(duplicates[:10])+(' و موارد بیشتر' if len(duplicates)>10 else ''))
        return redirect('/')
    used={int(x[0]) for x in c.execute('SELECT port FROM tunnels')}
    start_raw=request.form.get('port','').strip()
    if start_raw:
        try:
            start_port=int(start_raw)
        except ValueError:
            c.close()
            flash('پورت شروع معتبر نیست.')
            return redirect('/')
        if start_port<PMIN or start_port>PMAX:
            c.close()
            flash('پورت شروع خارج از محدوده مجاز است.')
            return redirect('/')
        ports=list(range(start_port,PMAX+1))
        ports=[p for p in ports if p not in used]
        if len(ports)<len(domains):
            c.close()
            flash('از پورت شروع انتخاب‌شده، تعداد پورت آزاد کافی برای همه دامنه‌ها وجود ندارد.')
            return redirect('/')
        ports=ports[:len(domains)]
    else:
        ports=[p for p in range(PMIN,PMAX+1) if p not in used][:len(domains)]
        if len(ports)<len(domains):
            c.close()
            flash('تعداد پورت آزاد برای ثبت همه دامنه‌ها کافی نیست.')
            return redirect('/')
    created=[]
    try:
        now=time.time()
        for domain,port in zip(domains,ports):
            cur=c.execute('INSERT INTO tunnels(domain,resolver,port,cert,enabled,health_state,last_started,upstream_username,upstream_password) VALUES(?,?,?,?,1,?,?,?,?)',
                          (domain,'\n'.join(dns),port,cert,'recovering',now,upstream_username,upstream_password))
            created.append((cur.lastrowid,domain,port))
        c.commit()
    except Exception as e:
        c.rollback()
        c.close()
        flash('ثبت گروهی انجام نشد و هیچ دامنه‌ای ثبت نشد: '+str(e))
        return redirect('/')
    c.close()
    succeeded=0
    failed=[]
    for tunnel_id,domain,port in created:
        try:
            c=db()
            row=c.execute('SELECT * FROM tunnels WHERE id=?',(tunnel_id,)).fetchone()
            c.close()
            make_unit(row)
            reset_log_cursor(row)
            result=ctl('enable','--now',unit(tunnel_id))
            now=time.time()
            if result.returncode==0:
                update(tunnel_id,enabled=1,health_state='recovering',retry_at=None,last_started=now,last_check=now,last_error='')
                succeeded+=1
            else:
                err=(result.stderr or result.stdout).strip() or 'systemd نتوانست سرویس را اجرا کند.'
                update(tunnel_id,enabled=1,health_state='cooldown',retry_at=now+COOLDOWN,last_started=now,last_down=now,last_error=err,failure_count=1)
                failed.append(domain+': '+err)
        except Exception as e:
            failed.append(domain+': '+str(e))
    summary='افزودن گروهی پایان یافت: '+str(len(created))+' دامنه ثبت شد؛ '+str(succeeded)+' تونل با موفقیت راه‌اندازی شد.'
    if failed:
        summary+=' خطا در راه‌اندازی: '+' | '.join(failed[:5])
        if len(failed)>5:
            summary+=' | و '+str(len(failed)-5)+' مورد دیگر'
    flash(summary)
    return redirect('/')

@app.post('/upstream-auth/<int:i>')
@require_login
def upstream_auth_edit(i):
    check_csrf()
    username=request.form.get('upstream_username','').strip()
    password=request.form.get('upstream_password','')
    try:
        if not username and not password:
            flash('برای حذف اعتبارنامه از دکمه حذف کامل استفاده کن؛ فرم خالی تغییری اعمال نمی‌کند.')
        else:
            new_id,changed=recreate_tunnel_credentials(i,username,password)
            flash(f'اعتبارنامه به‌روزرسانی شد؛ تونل با شناسه جدید {new_id} ساخته شد.' if changed else 'اعتبارنامه بدون تغییر باقی ماند.')
    except LookupError:abort(404)
    except Exception as e:flash('تغییر اعتبارنامه انجام نشد: '+str(e))
    return redirect('/')

@app.post('/upstream-auth/<int:i>/clear')
@require_login
def upstream_auth_clear(i):
    check_csrf()
    print(f'[UPSTREAM-AUTH-CLEAR] Requested tunnel_id={i}',flush=True)
    try:
        new_id, changed = recreate_tunnel_credentials(i, clear=True)
        print(f'[UPSTREAM-AUTH-CLEAR] SUCCESS old_id={i} new_id={new_id} changed={changed}',flush=True)
        flash(f'اعتبارنامه مقصد حذف شد؛ تونل با همان دامنه، DNS و تنظیمات قبلی با شناسه {new_id} دوباره ساخته و اجرا شد.')
    except LookupError:
        app.logger.exception('[UPSTREAM-AUTH-CLEAR] Tunnel not found id=%s', i)
        abort(404)
    except Exception as e:
        app.logger.exception('[UPSTREAM-AUTH-CLEAR] FAILED tunnel_id=%s error=%s', i, e)
        print(f'[UPSTREAM-AUTH-CLEAR] FAILED tunnel_id={i} error={e}',flush=True)
        flash('حذف اعتبارنامه و بازسازی تونل انجام نشد: ' + str(e))
    return redirect('/')

@app.route('/api/tunnels/<int:i>/credentials',methods=['PUT','PATCH','DELETE'])
@require_api_key
def api_tunnel_credentials(i):
    if request.method=='DELETE':
        clear=True;username=password=None
    else:
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict):return jsonify(error='JSON object required'),400
        username=payload.get('username',payload.get('upstream_username'))
        password=payload.get('password',payload.get('upstream_password'))
        if not isinstance(username,str) or not isinstance(password,str):
            return jsonify(error='username and password strings are required'),400
        username=username.strip()
        if not username or not password:return jsonify(error='Both fields must be non-empty; use DELETE to clear'),400
        clear=False
    try:
        new_id,changed=recreate_tunnel_credentials(i,username,password,clear)
        return jsonify(ok=True,changed=changed,previous_id=i,id=new_id,
                       action='cleared' if clear else 'updated')
    except LookupError:return jsonify(error='Tunnel not found'),404
    except ValueError as e:return jsonify(error=str(e)),400
    except Exception as e:return jsonify(error=str(e)),500

@app.post('/dns/<int:i>')
@require_login
def dns_edit(i):
    check_csrf()
    try:dns=parse_resolvers(request.form.get('resolvers',''))
    except ValueError as e:flash(str(e));return redirect('/')
    c=db();r=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    if not r:abort(404)
    update(i,resolver='\n'.join(dns));c=db();r=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    try:
        make_unit(r)
        if r['enabled']:
            reset_log_cursor(r);now=time.time();mark_tunnel_restarting(i,now);z=ctl('restart',unit(i))
            if z.returncode!=0:
                err=(z.stderr or z.stdout).strip() or 'systemd restart failed'
                update(i,health_state='cooldown',retry_at=time.time()+COOLDOWN,last_error=err,last_down=time.time())
            flash('DNS ذخیره و تونل ری‌استارت شد؛ بررسی اتصال از ابتدا آغاز شد.' if z.returncode==0 else 'DNS ذخیره شد اما ری‌استارت ناموفق بود: '+(z.stderr or z.stdout).strip())
        else:flash('DNS ذخیره شد؛ تونل دستی متوقف است.')
    except Exception as e:flash('خطا در ذخیره DNS: '+str(e))
    return redirect('/')
@app.post('/action/all/<act>')
@require_login
def action_all(act):
    check_csrf()
    if act not in ('start','stop','restart'):
        abort(404)
    c=db(); rows=c.execute('SELECT * FROM tunnels ORDER BY id').fetchall(); c.close()
    if not rows:
        flash('هیچ تونلی برای انجام عملیات وجود ندارد.')
        return redirect('/')

    # Run services sequentially to avoid a sudden CPU/network spike.
    succeeded=0; failed=[]; now=time.time()
    if act=='stop':
        for r in rows:
            i=r['id']; z=ctl('disable','--now',unit(i))
            if z.returncode==0:
                update(i,enabled=0,health_state='manual',retry_at=None,last_error='')
                succeeded+=1
            else:
                failed.append(f"{r['domain']}: {(z.stderr or z.stdout).strip() or 'systemctl error'}")
        label='توقف'
    else:
        targets=[r for r in rows if act=='start' or r['enabled']]
        prepared=[]
        for r in targets:
            try:
                make_unit(r, reload_systemd=False)
                prepared.append(r)
            except Exception as e:
                failed.append(f"{r['domain']}: {e}")
        reload_result=ctl('daemon-reload')
        if reload_result.returncode!=0:
            failed.append('systemd daemon-reload: '+(reload_result.stderr or reload_result.stdout).strip())
        else:
            for r in prepared:
                i=r['id']
                try:
                    reset_log_cursor(r)
                    en=ctl('enable',unit(i))
                    if en.returncode==0 and act=='restart':
                        mark_tunnel_restarting(i,now)
                    z=ctl('restart' if act=='restart' else 'start',unit(i)) if en.returncode==0 else en
                    if z.returncode==0:
                        update(i,enabled=1,health_state='recovering',retry_at=None,last_started=now,last_error='')
                        SUSPECT_SINCE.pop(i,None)
                        succeeded+=1
                    else:
                        err=(z.stderr or z.stdout).strip() or 'systemd نتوانست سرویس را اجرا کند.'
                        update(i,enabled=1,health_state='cooldown',retry_at=now+COOLDOWN,last_started=now,last_down=now,last_error=err,failure_count=(r['failure_count'] or 0)+1)
                        failed.append(f"{r['domain']}: {err}")
                except Exception as e:
                    failed.append(f"{r['domain']}: {e}")
        label='اجرا' if act=='start' else 'ری‌استارت'
        if act=='restart' and not targets:
            flash('هیچ تونل فعالی برای ری‌استارت وجود ندارد؛ تونل‌های متوقف‌شده بدون تغییر باقی ماندند.')
            return redirect('/')

    summary=f"عملیات {label} گروهی: {succeeded} مورد موفق از {len(rows) if act=='stop' else len(targets)} مورد."
    if failed:
        summary += ' خطاها: ' + ' | '.join(failed[:5])
        if len(failed)>5: summary += f" | و {len(failed)-5} خطای دیگر"
    flash(summary)
    return redirect('/')


@app.post('/action/<int:i>/<act>')
@require_login
def action(i,act):
    check_csrf();c=db();r=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    if not r:abort(404)
    if act in ('start','restart'):
        try:
            make_unit(r);reset_log_cursor(r);ctl('enable',unit(i));now=time.time()
            if act=='restart':mark_tunnel_restarting(i,now)
            z=ctl('restart' if act=='restart' else 'start',unit(i))
            if z.returncode==0:
                update(i,enabled=1,health_state='recovering',retry_at=None,last_started=now,last_error='')
                SUSPECT_SINCE.pop(i,None)
                flash('تونل ری‌استارت شد؛ بررسی اتصال از ابتدا آغاز شد.' if act=='restart' else 'تونل راه‌اندازی شد.')
            else:
                err=(z.stderr or z.stdout).strip() or 'systemd start/restart failed'
                update(i,enabled=1,health_state='cooldown',retry_at=time.time()+COOLDOWN,last_started=now,last_down=time.time(),last_error=err)
                flash('خطا در اجرا: '+err)
        except Exception as e:flash('خطا: '+str(e))
    elif act=='stop':
        ctl('stop',unit(i));update(i,enabled=0,health_state='manual',retry_at=None,last_error='');flash('توقف دستی انجام شد.')
    elif act=='delete':
        try:
            delete_tunnel_fully(i)
            flash('تونل و تمام منابع وابسته حذف شدند.')
        except Exception as e:flash('حذف تونل انجام نشد: '+str(e))
    else:abort(404)
    return redirect('/')
@app.route('/logs/<int:i>')
@require_login
def logs(i):
    c=db();r=c.execute('SELECT * FROM tunnels WHERE id=?',(i,)).fetchone();c.close()
    if not r:abort(404)
    z=ctl('status','--no-pager','-n','80',unit(i));out=(z.stdout+'\n'+z.stderr)[-16000:]
    return f'''<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><a href="/">بازگشت</a><h3>{escape(r["domain"])}</h3><pre dir="ltr">{escape(out)}</pre></html>'''

if __name__=='__main__':
    c=db();existing=c.execute('SELECT * FROM tunnels').fetchall();c.close()
    # Upgrade existing installations to the SOCKS gateway layout. Existing
    # tunnel credentials default to disabled, preserving prior no-auth access.
    for row in existing:
        try:make_unit(row,reload_systemd=False)
        except Exception as e:print(f'Could not migrate tunnel {row["id"]}: {e}',flush=True)
    if existing:
        ctl('daemon-reload')
        for row in existing:
            if row['enabled']:
                ctl('restart',unit(row['id']))
    threading.Thread(target=alert_worker,daemon=True,name='slipstream-alert-worker').start()
    threading.Thread(target=health_prober,daemon=True,name='slipstream-health-prober').start()
    threading.Thread(target=monitor,daemon=True,name='slipstream-health-monitor').start()
    threading.Thread(target=traffic_sampler,daemon=True,name='slipstream-traffic-sampler').start()
    threading.Thread(target=lb_supervisor,daemon=True,name='slipstream-lb-supervisor').start()
    app.run(host=PANEL_HOST,port=PANEL_PORT,debug=False,use_reloader=False)
