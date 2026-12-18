import os, sys, json, traceback, struct, math, base64, webbrowser
from functools import lru_cache
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "DOOM.WAD")
if not os.path.isfile(PATH):
    sys.exit("WAD не найден: " + PATH)
with open(PATH, "rb") as f:
    WAD = f.read()

def name(b): return b.split(b"\0")[0].decode("latin1").upper()

LUMPS, INDEX = [], {}
if WAD[:4] not in (b"IWAD", b"PWAD") or len(WAD) < 12:
    sys.exit("Это не WAD-файл: " + PATH)
_, count, offset = struct.unpack_from("<4sii", WAD)
for i in range(count):
    pos, size, raw = struct.unpack_from("<ii8s", WAD, offset + i * 16)
    LUMPS.append((name(raw), pos, size))
    INDEX[name(raw)] = i

def data(i): return WAD[LUMPS[i][1]:LUMPS[i][1] + LUMPS[i][2]]
def lump(n): return data(INDEX[n])
def records(b, fmt): return list(struct.iter_unpack(fmt, b[:len(b) // struct.calcsize(fmt) * struct.calcsize(fmt)]))

for need in ("PLAYPAL", "PNAMES", "TEXTURE1", "S_START", "S_END"):
    if need not in INDEX:
        sys.exit("В WAD нет блока %s: нужен полный IWAD (DOOM.WAD, Freedoom)" % need)

MAPS = {LUMPS[i][0]: i for i in range(len(LUMPS) - 1) if LUMPS[i + 1][0] == "THINGS"}
MAP_NAMES = list(MAPS.keys())
PAL = [lump("PLAYPAL")[i * 3:i * 3 + 3] + b"\xff" for i in range(256)]
PNAMES = [name(r[0]) for r in records(lump("PNAMES")[4:], "<8s")]

TEXTURES = {}
for tl in ("TEXTURE1", "TEXTURE2"):
    if tl not in INDEX:
        continue
    b = lump(tl)
    for off in struct.unpack_from("<%di" % struct.unpack_from("<i", b)[0], b, 4):
        n, _, w, h, _, pc = struct.unpack_from("<8sihhih", b, off)
        TEXTURES[name(n)] = (w, h, [struct.unpack_from("<hhh", b, off + 22 + k * 10) for k in range(pc)])

SPRITES = {}
for i in range(INDEX["S_START"] + 1, INDEX["S_END"]):
    n = LUMPS[i][0]
    if len(n) >= 6 and n[5] in "01":
        SPRITES.setdefault(n[:5], i)

THINGS = dict((int(k), v) for k, v in (p.split(":") for p in (
    "3004:POSS 9:SPOS 3001:TROO 3002:SARG 58:SARG 3005:HEAD 3003:BOSS 3006:SKUL 16:CYBR 7:SPID 2035:BAR1 "
    "2001:SHOT 2002:MGUN 2003:LAUN 2004:PLAS 2005:CSAW 2006:BFUG 2007:CLIP 2008:SHEL 2010:ROCK 2011:STIM "
    "2012:MEDI 2013:SOUL 2014:BON1 2015:BON2 2018:ARM1 2019:ARM2 2028:COLU 2046:BROK 2047:CELL 2048:AMMO "
    "2049:SBOX 8:BPAK 5:BKEY 6:YKEY 13:RKEY 40:BSKU 39:YSKU 38:RSKU 35:CBRA 44:TBLU 45:TGRN 46:TRED "
    "48:ELEC 2022:PINV 2023:PSTR 2024:PINS 2025:SUIT 2026:PMAP 2045:PVIS").split()))

FULLBRIGHT = {2035, 2028, 35, 44, 45, 46, 48, 2013, 2022, 2023, 2024, 2045}

def blit(canvas, W, H, b, ox, oy):
    w = struct.unpack_from("<h", b)[0]
    for x, o in enumerate(struct.unpack_from("<%di" % w, b, 8)):
        if not 0 <= ox + x < W:
            continue
        while b[o] != 255:
            top, n = b[o], b[o + 1]
            for j in range(n):
                y = oy + top + j
                if 0 <= y < H:
                    p = (y * W + ox + x) * 4
                    canvas[p:p + 4] = PAL[b[o + 3 + j]]
            o += n + 4

def pack(w, h, px): return [w, h, base64.b64encode(bytes(px)).decode()]

@lru_cache(maxsize=None)
def wall(n):
    w, h, patches = TEXTURES[n]
    px = bytearray(w * h * 4)
    for ox, oy, p in patches:
        if 0 <= p < len(PNAMES) and PNAMES[p] in INDEX:
            blit(px, w, h, lump(PNAMES[p]), ox, oy)
    return pack(w, h, px)

@lru_cache(maxsize=None)
def flat(n): return pack(64, 64, b"".join(PAL[c] for c in lump(n)[:4096]))

@lru_cache(maxsize=None)
def sprite(i):
    b = data(i)
    w, h, left, top = struct.unpack_from("<4h", b)
    px = bytearray(w * h * 4)
    blit(px, w, h, b, 0, 0)
    return pack(w, h, px), left, top

def clip(poly, x, y, dx, dy, sign):
    if len(poly) < 3:
        return []
    eps = 1e-4 * math.hypot(dx, dy)
    dist = [sign * ((px - x) * dy - (py - y) * dx) + eps for px, py in poly]
    out = []
    for i, a in enumerate(poly):
        j = (i + 1) % len(poly)
        b, da, db = poly[j], dist[i], dist[j]
        if da >= 0:
            out.append(a)
        if (da >= 0) != (db >= 0):
            t = da / (da - db)
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out

@lru_cache(maxsize=4)
def level(m):
    base = MAPS[m]
    part = lambda k, fmt: records(data(base + k), fmt)
    things = part(1, "<5h")
    lines = part(2, "<7H")
    sides = part(3, "<hh8s8s8sH")
    verts = part(4, "<hh")
    segs = part(5, "<6H")
    ssecs = part(6, "<2H")
    nodes = part(7, "<4h8h2H")
    sectors = part(8, "<hh8s8shhh")
    tex = {}

    def use(prefix, n, fn):
        if n != "-" and n in (TEXTURES if prefix == "T:" else INDEX):
            tex[prefix + n] = fn(n)
        return n

    secs = [[s[0], s[1], use("F:", name(s[2]), flat), use("F:", name(s[3]), flat), s[4]] for s in sectors]

    def side(i):
        if i == 0xFFFF:
            return None
        xo, yo, up, low, mid, sec = sides[i]
        return [xo, yo] + [use("T:", name(t), wall) for t in (up, low, mid)] + [sec]

    walls = [[*verts[a], *verts[b], flags, special, side(r), side(l)] for a, b, flags, special, _, r, l in lines]
    subs = [None] * len(ssecs)

    def walk(child, poly):
        if child & 0x8000:
            i = child & 0x7FFF
            num, first = ssecs[i]
            for v1, v2, _, line, s, _ in segs[first:first + num]:
                x, y = verts[v1]
                poly = clip(poly, x, y, verts[v2][0] - x, verts[v2][1] - y, 1)
            _, _, _, line, s, _ = segs[first]
            subs[i] = [sides[lines[line][5 + s]][5], [[round(x, 2), round(y, 2)] for x, y in poly]]
            return
        n = nodes[child]
        walk(n[12], clip(poly, *n[:4], 1))
        walk(n[13], clip(poly, *n[:4], -1))

    walk(len(nodes) - 1, [(-32768, -32768), (-32768, 32767), (32767, 32767), (32767, -32768)])
    bsp = [[*n[:4], n[12], n[13]] for n in nodes]

    def sector_at(x, y):
        c = len(bsp) - 1
        while not c & 0x8000:
            n = bsp[c]
            c = n[4] if (x - n[0]) * n[3] - (y - n[1]) * n[2] > 0 else n[5]
        return subs[c & 0x7FFF][0]

    objects, start = [], [0, 0, 0]
    for x, y, angle, kind, flags in things:
        if kind == 1:
            start = [x, y, angle]
        elif kind in THINGS and flags & 2 and not flags & 16 and THINGS[kind] + "A" in SPRITES:
            i = SPRITES[THINGS[kind] + "A"]
            img, left, top = sprite(i)
            key = "S:" + LUMPS[i][0]
            tex[key] = img
            objects.append([x, y, key, left, top, sector_at(x, y), 1 if kind in FULLBRIGHT else 0])

    return json.dumps(dict(tex=tex, sec=secs, lines=walls, subs=subs, nodes=bsp,
                           things=objects, start=start)).encode()

HTML = r"""<!doctype html><meta charset="utf-8"><title>DOOM · Python</title>
<style>
html,body{margin:0;height:100%;overflow:hidden;background:#000;color:#fff;font:14px monospace}
canvas{width:100%;height:100%;display:block}
div{position:fixed;left:8px;top:8px;background:#0009;padding:6px 8px}
</style>
<canvas></canvas>
<div><b id="fps">FPS: --</b> <select id="map"></select><br>
WASD/↑↓ — ход · ←→/мышь — поворот · E/Пробел — дверь · Shift — бег · клик — захват мыши</div>
<script>
const $=s=>document.querySelector(s),c=$('canvas'),gl=c.getContext('webgl2',{antialias:false});
if(!gl){document.body.textContent='Нужен браузер с WebGL2';throw 0}
function shader(type,src){const s=gl.createShader(type);gl.shaderSource(s,src);gl.compileShader(s);
 if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw gl.getShaderInfoLog(s);return s}
const pr=gl.createProgram();
gl.attachShader(pr,shader(gl.VERTEX_SHADER,`#version 300 es
layout(location=0) in vec3 p;layout(location=1) in vec2 t;layout(location=2) in float l;
uniform vec3 eye;uniform vec2 dir;uniform float asp;out vec2 v;out float s;
void main(){vec3 d=p-eye;float f=dot(d.xy,dir),r=d.x*dir.y-d.y*dir.x;v=t;
s=l*clamp(1.25-f/2500.,.3,1.);gl_Position=vec4(r*1.4/asp,d.z*1.4,f*1.0001-2.,f);}`));
gl.attachShader(pr,shader(gl.FRAGMENT_SHADER,`#version 300 es
precision highp float;uniform sampler2D x;in vec2 v;in float s;out vec4 o;
void main(){vec4 k=texture(x,v);if(k.a<.5)discard;o=vec4(k.rgb*s,1);}`));
gl.linkProgram(pr);gl.useProgram(pr);gl.enable(gl.DEPTH_TEST);gl.clearColor(.25,.28,.36,1);
const uEye=gl.getUniformLocation(pr,'eye'),uDir=gl.getUniformLocation(pr,'dir'),uAsp=gl.getUniformLocation(pr,'asp');
const DOORS=[1,26,27,28,31,32,33,34,117,118],P={x:0,y:0,z:0,a:0},K={},moving=new Map();
let D=null,T={},walls=[],dyn=gl.createBuffer();

function put(B,key,x,y,z,u,v,l){(B[key]||(B[key]=[])).push(x,y,z,u,v,l)}
function quad(B,key,a,b,z0,z1,u0,len,top,l){const t=T[key];if(!t||z1<=z0)return;
 const s=u0/t.w,e=(u0+len)/t.w,hi=(top-z1)/t.h,lo=(top-z0)/t.h;
 for(const q of [[a,z0,s,lo],[b,z0,e,lo],[b,z1,e,hi],[a,z0,s,lo],[b,z1,e,hi],[a,z1,s,hi]])
  put(B,key,q[0][0],q[0][1],q[1],q[2],q[3],l)}
function bind(a){gl.bindBuffer(gl.ARRAY_BUFFER,a);
 for(const [i,n,o] of [[0,3,0],[1,2,12],[2,1,20]]){gl.enableVertexAttribArray(i);gl.vertexAttribPointer(i,n,gl.FLOAT,false,24,o)}}

function build(){const B={};
 for(const [si,poly] of D.subs){if(poly.length<3)continue;const [f,cl,ff,cf,light]=D.sec[si];
  for(const [z,n] of [[f,ff],[cl,cf]]){const key='F:'+n;if(n==='F_SKY1'||!T[key])continue;
   for(let i=1;i<poly.length-1;i++)for(const [x,y] of [poly[0],poly[i],poly[i+1]])put(B,key,x,y,z,x/64,-y/64,light/255)}}
 for(const [x1,y1,x2,y2,flags,,front,back] of D.lines){
  const len=Math.hypot(x2-x1,y2-y1),shade=y1===y2?-16:x1===x2?16:0;
  const nx=(y2-y1)/(len||1)*.05,ny=-(x2-x1)/(len||1)*.05;
  for(const [s,o,a,b,off] of [[front,back,[x1,y1],[x2,y2],1],[back,front,[x2,y2],[x1,y1],-1]]){
   if(!s)continue;
   const [xo,yo,up,low,mid,si]=s,[f,cl,,cf,light]=D.sec[si],l=(light+shade)/255,th=n=>T['T:'+n]?.h||0;
   const q=(n,z0,z1,top,pa=a,pb=b)=>quad(B,'T:'+n,pa,pb,z0,z1,xo,len,top+yo,l);
   if(!o){q(mid,f,cl,flags&16?f+th(mid):cl);continue}
   const [of,oc,,ocf]=D.sec[o[5]];
   if(of>f)q(low,f,Math.min(of,cl),flags&16?cl:of);
   if(oc<cl&&!(cf==='F_SKY1'&&ocf==='F_SKY1'))q(up,Math.max(oc,f),cl,flags&8?cl:oc+th(up));
   const bot=Math.max(f,of),tp=Math.min(cl,oc),top=(flags&16?bot+th(mid):tp)+yo;
   const ma=[a[0]+nx*off,a[1]+ny*off],mb=[b[0]+nx*off,b[1]+ny*off];
   q(mid,Math.max(bot,top-th(mid)),Math.min(tp,top),top-yo,ma,mb)}}
 for(const w of walls)gl.deleteBuffer(w.buf);
 walls=Object.entries(B).map(([key,v])=>{const buf=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,buf);
  gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(v),gl.STATIC_DRAW);return{key,buf,n:v.length/6}})}

function sectorAt(x,y){let n=D.nodes.length-1;while(n<32768){const N=D.nodes[n];
 n=(x-N[0])*N[3]-(y-N[1])*N[2]>0?N[4]:N[5]}return D.sec[D.subs[n-32768][0]]}
function closest(L){const [x1,y1,x2,y2]=L,dx=x2-x1,dy=y2-y1;
 const t=Math.max(0,Math.min(1,((P.x-x1)*dx+(P.y-y1)*dy)/(dx*dx+dy*dy||1)));return[x1+dx*t,y1+dy*t]}
function move(dx,dy){const n=Math.ceil(Math.hypot(dx,dy)/8);
 for(let i=0;i<n;i++){const floor=sectorAt(P.x,P.y)[0];P.x+=dx/n;P.y+=dy/n;
  for(const L of D.lines){const [cx,cy]=closest(L),d=Math.hypot(P.x-cx,P.y-cy);if(d>=16||d===0)continue;
   let solid=!L[7]||(L[4]&1);
   if(!solid){const a=D.sec[L[6][5]],b=D.sec[L[7][5]],lo=Math.max(a[0],b[0]),hi=Math.min(a[1],b[1]);
    solid=hi-lo<56||lo-floor>24||hi-floor<56}
   if(solid){P.x=cx+(P.x-cx)/d*16;P.y=cy+(P.y-cy)/d*16}}}}
function openDoor(){
 for(const L of D.lines){if(!DOORS.includes(L[5])||!L[7])continue;
  const [cx,cy]=closest(L),dx=cx-P.x,dy=cy-P.y;
  if(Math.hypot(dx,dy)>72||dx*Math.cos(P.a)+dy*Math.sin(P.a)<=0)continue;
  const door=L[7][5],sec=D.sec[door],near=[];
  for(const M of D.lines){if(!M[7])continue;const a=M[6][5],b=M[7][5];
   if(a===door&&b!==door)near.push(D.sec[b][1]);if(b===door&&a!==door)near.push(D.sec[a][1])}
  if(!near.length)continue;
  const openH=Math.max(sec[0],Math.min(...near)-4);
  moving.set(door,sec[1]>sec[0]+4?sec[0]:openH)}}

let loadId=0;
async function load(m){D=null;const id=++loadId;$('#fps').textContent='Загрузка…';
 let j;try{const r=await fetch('/data?m='+m);if(!r.ok)throw r.status;j=await r.json()}
 catch(e){$('#fps').textContent='Ошибка загрузки '+m+' ('+e+')';return}
 if(id!==loadId)return;
 for(const t of Object.values(T))gl.deleteTexture(t.tex);T={};moving.clear();
 for(const [key,[w,h,b]] of Object.entries(j.tex)){const tex=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,tex);
  gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,w,h,0,gl.RGBA,gl.UNSIGNED_BYTE,Uint8Array.from(atob(b),s=>s.charCodeAt(0)));
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.NEAREST);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.NEAREST);
  if(key[0]==='S'){gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE)}
  T[key]={tex,w,h}}
 D=j;[P.x,P.y]=j.start;P.a=j.start[2]*Math.PI/180;P.z=sectorAt(P.x,P.y)[0]+41;build()}

let last=performance.now(),frames=0,mark=last;
function frame(now){requestAnimationFrame(frame);const dt=Math.min((now-last)/1000,.05);last=now;frames++;
 if(!D){frames=0;mark=now;return}
 if(now-mark>=500){$('#fps').textContent='FPS: '+Math.round(frames*1000/(now-mark));frames=0;mark=now}
 const fw=((K.KeyW||K.ArrowUp)?1:0)-((K.KeyS||K.ArrowDown)?1:0),st=(K.KeyD?1:0)-(K.KeyA?1:0);
 P.a+=((K.ArrowLeft?1:0)-(K.ArrowRight?1:0))*2.6*dt;
 const sp=(K.ShiftLeft||K.ShiftRight?480:280)*dt/(Math.hypot(fw,st)||1),cs=Math.cos(P.a),sn=Math.sin(P.a);
 if(fw||st)move((cs*fw+sn*st)*sp,(sn*fw-cs*st)*sp);
 if(moving.size){
  for(const [s,to] of moving){const cur=D.sec[s][1],step=140*dt;
   D.sec[s][1]=cur<to?Math.min(to,cur+step):Math.max(to,cur-step);
   if(D.sec[s][1]===to)moving.delete(s)}
  build()}
 P.z+=(sectorAt(P.x,P.y)[0]+41-P.z)*Math.min(1,dt*14);
 const w=innerWidth,h=innerHeight;if(c.width!==w||c.height!==h){c.width=w;c.height=h;gl.viewport(0,0,w,h)}
 gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
 gl.uniform3f(uEye,P.x,P.y,P.z);gl.uniform2f(uDir,Math.cos(P.a),Math.sin(P.a));gl.uniform1f(uAsp,w/h);
 for(const b of walls){gl.bindTexture(gl.TEXTURE_2D,T[b.key].tex);bind(b.buf);gl.drawArrays(gl.TRIANGLES,0,b.n)}
 const B={},rx=Math.sin(P.a),ry=-Math.cos(P.a);
 for(const [x,y,key,left,top,si,fb] of D.things){const t=T[key],s=D.sec[si],z=s[0]+top,l=fb?1:s[4]/255;
  const a=[x-rx*left,y-ry*left],b=[a[0]+rx*t.w,a[1]+ry*t.w];
  for(const q of [[a,z-t.h,0,1],[b,z-t.h,1,1],[b,z,1,0],[a,z-t.h,0,1],[b,z,1,0],[a,z,0,0]])put(B,key,q[0][0],q[0][1],q[1],q[2],q[3],l)}
 for(const [key,v] of Object.entries(B)){gl.bindTexture(gl.TEXTURE_2D,T[key].tex);bind(dyn);
  gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(v),gl.STREAM_DRAW);gl.drawArrays(gl.TRIANGLES,0,v.length/6)}}

addEventListener('keydown',e=>{if(e.target&&e.target.tagName==='SELECT')e.target.blur();if(e.code.startsWith('Arrow')||e.code==='Space')e.preventDefault();
 K[e.code]=true;if(D&&!e.repeat&&(e.code==='KeyE'||e.code==='Space'))openDoor()});
addEventListener('keyup',e=>K[e.code]=false);
addEventListener('blur',()=>{for(const k in K)K[k]=false});
addEventListener('mousemove',e=>{if(document.pointerLockElement===c)P.a-=e.movementX*.0025});
c.onclick=()=>c.requestPointerLock();
const MAPS=__MAPS__;
for(const m of MAPS)$('#map').add(new Option(m));
$('#map').onchange=e=>{e.target.blur();load(e.target.value)};
load(MAPS[0]);requestAnimationFrame(frame);
</script>"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            body, kind = HTML.replace("__MAPS__", json.dumps(MAP_NAMES)).encode(), "text/html; charset=utf-8"
        elif url.path == "/data" and parse_qs(url.query).get("m", [""])[0] in MAPS:
            try:
                body, kind = level(parse_qs(url.query)["m"][0]), "application/json"
            except Exception:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "error.log"), "a") as log:
                    log.write(traceback.format_exc() + "\n")
                return self.send_error(500, "Ошибка уровня, см. error.log")
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", 8000))), Handler)
    address = "http://127.0.0.1:%d/" % server.server_port
    print("Игра:", address, "(Ctrl+C — выход)")
    webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
