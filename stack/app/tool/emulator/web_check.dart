// 模擬器用的進入點：拿假頁面試內嵌網頁外殼。不會編進安裝檔。
// powershell -File tool\build_release.ps1 -Runtime <runtime> -Task emu -Entry tool/emulator/web_check.dart -Out <暫存>
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:buddy_app/theme/theme.dart';
import 'package:buddy_app/web/page_server.dart';
import 'package:buddy_app/web/web_shell.dart';

const _html = '''
<!doctype html><html><head><meta name="viewport" content="width=device-width">
<style>body{font:16px sans-serif;margin:12px}canvas{width:120px;height:120px}button,input{font-size:16px;margin:4px;padding:8px}#log{white-space:pre-wrap}</style></head><body>
<canvas id="gl" width="120" height="120"></canvas>
<div><button id="alert">alert</button><button id="confirm">confirm</button><button id="prompt">prompt</button><button id="layer">打開一層</button><button id="hash">下一頁</button><a href="https://example.com/">外面的網站</a></div>
<div id="open" hidden>這一層按返回會收掉</div><div id="log"></div>
<div style="height:900px"></div><input id="last" placeholder="最下面的一格">
<script>
const log=t=>{document.getElementById("log").textContent+=t+"\\n";XlApp.postMessage(t)};
const on=(id,f)=>document.getElementById(id).onclick=f;
window.xlReceive=m=>log("收到 "+JSON.stringify(m));
window.xlBack=()=>{const o=document.getElementById("open");if(o.hidden)return false;o.hidden=true;log("收掉一層");return true};
on("alert",()=>{alert("一段話");log("alert 完")});on("confirm",()=>log("confirm "+confirm("確定嗎？")));
on("prompt",()=>log("prompt "+JSON.stringify(prompt("新的名字：","夥伴"))));
on("layer",()=>document.getElementById("open").hidden=false);on("hash",()=>location.hash="p"+Date.now());
document.getElementById("last").onfocus=()=>setTimeout(()=>{const r=document.getElementById("last").getBoundingClientRect();log("輸入框看得到 "+(r.top>=0&&r.bottom<=innerHeight))},1200);
const gl=document.getElementById("gl").getContext("webgl2",{preserveDrawingBuffer:true});
if(!gl)log("webgl2 沒有");else{
  const s=(t,x)=>{const o=gl.createShader(t);gl.shaderSource(o,x);gl.compileShader(o);return o},p=gl.createProgram();
  gl.attachShader(p,s(gl.VERTEX_SHADER,"#version 300 es\\nvoid main(){vec2 v=vec2(gl_VertexID==1?3.:-1.,gl_VertexID==2?3.:-1.);gl_Position=vec4(v,0,1);}"));
  gl.attachShader(p,s(gl.FRAGMENT_SHADER,"#version 300 es\\nprecision mediump float;out vec4 c;void main(){c=vec4(.2,.4,1.,1.);}"));
  gl.linkProgram(p);gl.useProgram(p);gl.drawArrays(gl.TRIANGLES,0,3);const d=new Uint8Array(4);gl.readPixels(60,60,1,1,gl.RGBA,gl.UNSIGNED_BYTE,d);log("webgl2 "+Array.from(d))}
let n=0;setInterval(()=>n++,100);window.xlTicks=()=>log("跑了 "+n);
try{const k=+localStorage.getItem("k")||0;localStorage.setItem("k",k+1);log("localStorage "+k)}catch(e){log("localStorage 不行")}
const go=(name,u)=>fetch(u).then(r=>log(name+" "+r.status)).catch(()=>log(name+" 擋下"));
go("自己的檔","data.json");go("外面","https://example.com/");go("別的埠","http://127.0.0.1:1/");
new Promise(r=>{const i=new Image();i.onload=()=>r("外面的圖 載到了");i.onerror=()=>r("外面的圖 擋下");i.src="https://www.google.com/favicon.ico"}).then(log);
</script></body></html>''';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final server = await PageServer.start({
    'app/index.html': () => utf8.encode(_html),
    'app/data.json': () => utf8.encode('{"ok":true}'),
  });
  runApp(MaterialApp(theme: buildAppTheme(Brightness.light), home: _Home(server)));
}

void _log(String text) => debugPrint('WEBCHECK $text');

class _Home extends StatelessWidget {
  const _Home(this.server);

  final PageServer server;

  void _open(BuildContext context, String title, WebSource source) {
    final shell = WebShellController();
    unawaited(
      Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (_) => WebPage(
            title: title,
            source: source,
            controller: shell,
            onMessage: (m) => _log('$title $m'),
            onReady: () => shell.send({'from': 'app', 'say': '嗨'}),
          ),
        ),
      ).then((_) => _log('$title 離開')),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          TextButton(
            onPressed: () => _open(context, 'SERVED', ServedPage(server.url('app/index.html'))),
            child: const Text('SERVED'),
          ),
          TextButton(onPressed: () => _open(context, 'WHOLE', const WholePage(_html)), child: const Text('WHOLE')),
          TextButton(
            onPressed: () => Navigator.push(context, MaterialPageRoute<void>(builder: (_) => _Clear(server))),
            child: const Text('CLEAR'),
          ),
          TextButton(onPressed: _plain, child: const Text('PLAIN')),
        ],
      ),
    ),
  );

  /// 網路安全設定：不加密的網址只有 127.0.0.1 能開。不經過外殼，直接問系統。
  Future<void> _plain() async {
    for (final url in ['http://10.0.2.2:15965/', 'http://example.com/', '${server.url('app/data.json')}']) {
      final done = Completer<String>();
      final page = WebViewController();
      await page.setNavigationDelegate(
        NavigationDelegate(
          onWebResourceError: (e) => done.isCompleted ? null : done.complete(e.description),
          onPageFinished: (_) => done.isCompleted ? null : done.complete('開了'),
        ),
      );
      await page.loadRequest(Uri.parse(url));
      _log(
        'PLAIN ${Uri.parse(url).host} ${await done.future.timeout(const Duration(seconds: 10), onTimeout: () => '沒回應')}',
      );
    }
  }
}

/// 透明的頁面疊在 App 自己的底色上；開關「看得到」時頁面要停、要再動。
class _Clear extends StatefulWidget {
  const _Clear(this.server);

  final PageServer server;

  @override
  State<_Clear> createState() => _ClearState();
}

class _ClearState extends State<_Clear> {
  final _shell = WebShellController();
  bool _active = true;

  @override
  Widget build(BuildContext context) => Scaffold(
    body: Container(
      decoration: const BoxDecoration(gradient: LinearGradient(colors: [Colors.orange, Colors.pink])),
      child: SafeArea(
        child: Column(
          children: [
            Row(
              children: [
                TextButton(
                  onPressed: () => setState(() => _active = !_active),
                  child: Text(_active ? 'PAUSE' : 'RESUME'),
                ),
                TextButton(onPressed: () => _shell.run('window.xlTicks()'), child: const Text('TICKS')),
              ],
            ),
            Expanded(
              child: WebShell(
                source: ServedPage(widget.server.url('app/index.html')),
                controller: _shell,
                transparent: true,
                active: _active,
                onMessage: (m) => _log('CLEAR $m'),
              ),
            ),
          ],
        ),
      ),
    ),
  );
}
