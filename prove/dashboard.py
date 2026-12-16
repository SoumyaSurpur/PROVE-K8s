import json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><meta charset=utf-8><title>PROVE live</title><style>
body{font:14px system-ui;margin:0;background:#0f1419;color:#e6e6e6}header{padding:10px 16px;background:#18202a;display:flex;gap:24px;align-items:center}
.pill{padding:2px 10px;border-radius:10px;background:#2a3644}#human{display:none;background:#7a241b;padding:10px 16px;font-weight:bold}main{display:grid;grid-template-columns:1fr 1fr;gap:12px;padding:12px}
.card{background:#18202a;border-radius:8px;padding:10px}h3{margin:0 0 6px;font-size:13px;color:#9fb3c8}canvas{width:100%;height:150px}
#log{height:300px;overflow:auto;font:12px ui-monospace,monospace;white-space:pre-wrap}.alarm{color:#ff9f43}.act{color:#54a0ff}.llm{color:#c8a2ff}.verify{color:#1dd1a1}.undo,.escalate,.gate{color:#ff6b6b}
@media(max-width:800px){main{grid-template-columns:1fr}}</style>
<header><b>PROVE live</b><span class=pill id=st></span><span id=meta></span></header>
<div id=human></div>
<div class=card id=health>Metric pipeline: waiting for first scrape</div>
<main><div class=card><h3>p95 latency (ms) vs SLO</h3><canvas id=c1></canvas></div><div class=card><h3>memory per pod (MB) vs limit</h3><canvas id=c2></canvas></div>
<div class=card><h3>CPU per pod (cores) vs limit</h3><canvas id=c3></canvas></div><div class=card><h3>Incident log</h3><div id=log></div></div></main>
<script>
const col=['#54a0ff','#1dd1a1','#feca57','#ff9ff3','#ff6b6b','#c8a2ff','#48dbfb'];
function draw(id,series,limit,viol){const c=document.getElementById(id),x=c.getContext('2d');c.width=c.clientWidth*2;c.height=300;x.scale(2,2);const W=c.clientWidth,H=150;x.clearRect(0,0,W,H);
let mx=limit*1.15;for(const s of series)for(const v of s.v)if(v!=null&&v>mx)mx=v;const n=Math.max(...series.map(s=>s.v.length),2);
const px=i=>i/(n-1)*W,py=v=>H-6-(v/mx)*(H-14);
if(viol){x.fillStyle='rgba(255,80,80,.15)';viol.forEach((b,i)=>{if(b)x.fillRect(px(i),0,W/n+1,H)})}
x.strokeStyle='#ff6b6b';x.setLineDash([4,3]);x.beginPath();x.moveTo(0,py(limit));x.lineTo(W,py(limit));x.stroke();x.setLineDash([]);
series.forEach((s,k)=>{x.strokeStyle=col[k%col.length];x.beginPath();let st=false;s.v.forEach((v,i)=>{if(v==null){st=false;return}st?x.lineTo(px(i),py(v)):x.moveTo(px(i),py(v));st=true});x.stroke();x.fillStyle=x.strokeStyle;x.fillText(s.n,4+k*70,10)})}
async function tick(){try{const s=await (await fetch('/state')).json();const T=s.ticks;document.getElementById('st').textContent=s.status;const h=document.getElementById('human');h.style.display=s.needs_human?'block':'none';h.textContent=s.needs_human?'Human review required for incident '+s.handoff+' · see '+(s.handoff_path||'handoff report'):'';
const mh=s.metric_health||{};document.getElementById('health').textContent='Metric pipeline: last scrape '+(mh.scrape_age_s==null?'never':mh.scrape_age_s.toFixed(1)+'s ago')+' · cumulative failures '+(mh.scrape_failures||0)+' · stale pods '+((mh.stale_pods||[]).join(', ')||'none')+' · monitoring blind '+((mh.blind_pods||[]).join(', ')||'no');
document.getElementById('meta').textContent='mode='+s.mode+'  pods ready '+(T.length?T[T.length-1].ready:0)+'  incidents '+s.incidents;
const viol=T.map(t=>t.violation);draw('c1',[{n:'p95',v:T.map(t=>t.lat)}],s.cfg.slo_ms,viol);
const pods=[...new Set(T.flatMap(t=>Object.keys(t.pods)))];
draw('c2',pods.map(p=>({n:p,v:T.map(t=>t.pods[p]?t.pods[p].mem_mb:null)})),s.cfg.mem_limit_mb,viol);
draw('c3',pods.map(p=>({n:p,v:T.map(t=>t.pods[p]&&t.pods[p].cpu!=null?t.pods[p].cpu:null)})),s.cfg.cpu_limit,viol);
const L=document.getElementById('log');L.innerHTML=s.events.slice(-60).map(e=>'<div class='+e.kind+'>'+new Date(e.t*1000).toLocaleTimeString()+' ['+e.kind+'] '+e.msg.replace(/</g,'&lt;')+'</div>').join('');L.scrollTop=L.scrollHeight}catch(e){}}
setInterval(tick,2000);tick();</script>"""

def serve(ctl, port=8501):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _reply(self, data, status=200):
            body=json.dumps(data).encode(); self.send_response(status); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_GET(self):
            if self.path.startswith("/state"):
                with ctl.lock: ticks = list(ctl.ticks)[-150:]
                health = dict(ctl.metric_health); health["scrape_age_s"] = None if health["last_scrape_at"] is None else max(0, round(time.time() - health["last_scrape_at"], 2))
                body = json.dumps({"ticks": ticks, "events": ctl.events[-80:], "status": ctl.status, "mode": ctl.mode, "metric_health": health,
                                   "incidents": len(ctl.incidents), "cfg": ctl.cfg, "needs_human": ctl.needs_human, "handoff": ctl.handoff,
                                   "handoff_path": (ctl.awaiting_record or {}).get("handoff_path"), "candidates": (ctl.awaiting_record or {}).get("candidates", [])}, default=str).encode(); ctype = "application/json"
            else: body = PAGE.encode(); ctype = "text/html; charset=utf-8"
            self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_POST(self):
            try:
                n=int(self.headers.get("Content-Length", "0")); data=json.loads(self.rfile.read(min(n,4096)))
                if self.path == "/approve": self._reply(ctl.approve(data.get("incident_id"), data.get("action")))
                elif self.path == "/dismiss": self._reply(ctl.dismiss(data.get("incident_id")))
                else: self._reply({"ok":False,"error":"unknown endpoint"},404)
            except Exception as e: self._reply({"ok":False,"error":str(e)[:200]},400)
    srv = ThreadingHTTPServer(("127.0.0.1", port), H); threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv
