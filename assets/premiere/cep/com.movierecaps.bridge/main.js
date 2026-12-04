// MovieRecaps bridge (4 Dec 2026): runs ExtendScript jobs inside Premiere Pro for the app.
// The way of the commentary setup's panel (D:\_video_creation, GJ SFX + Overlays): the app writes "<id>.job"
// ({"script": "<full .jsx path>"}) into %TEMP%\mr_ppro_bridge; this runs it with $.evalFile and writes
// "<id>.result": first line OK or ERROR, then what the script's last expression gave (the app's scripts give JSON).
// "alive.json" every 2 s says the bridge is running (and which Premiere). Invisible, started by Premiere itself.
var fs = require('fs'), path = require('path'), os = require('os');
var DIR = path.join(process.env.TEMP || os.tmpdir(), 'mr_ppro_bridge');
var busy = false, current = '', hostVersion = '', started = Date.now();
try { fs.mkdirSync(DIR, { recursive: true }); } catch (e) {}

function evalScript(code, cb) { window.__adobe_cep__.evalScript(code, cb || function () {}); }
function heartbeat() {
  var d = { t: Date.now(), busy: busy, job: current, host: hostVersion, pid: process.pid, started: started };
  try { fs.writeFileSync(path.join(DIR, 'alive.tmp'), JSON.stringify(d)); fs.renameSync(path.join(DIR, 'alive.tmp'), path.join(DIR, 'alive.json')); }
  catch (e) { try { fs.writeFileSync(path.join(DIR, 'alive.json'), JSON.stringify(d)); } catch (e2) {} }
}
function runJob(file) {
  var id = file.replace(/\.job$/, ''), jobPath = path.join(DIR, file), runPath = path.join(DIR, id + '.running'),
      resPath = path.join(DIR, id + '.result'), job;
  try { fs.renameSync(jobPath, runPath); job = JSON.parse(fs.readFileSync(runPath, 'utf8').replace(/^\uFEFF/, '')); }
  catch (e) { try { fs.writeFileSync(resPath, 'ERROR\nbad job file: ' + e); } catch (e2) {} return; }
  busy = true; current = path.basename(job.script || ''); heartbeat();
  var t0 = Date.now();
  var code = '(function(){var f=new File(' + JSON.stringify(String(job.script).replace(/\\/g, '/')) + ');' +
    'if(!f.exists)return "ERROR\\nscript not found: "+f.fsName;' +
    'try{var r=$.evalFile(f);return "OK\\n"+(r===undefined?"":String(r));}' +
    'catch(e){return "ERROR\\n"+e.toString()+" (line "+e.line+")";}})()';
  evalScript(code, function (res) {
    if (res === 'EvalScript error.' || res == null) res = 'ERROR\nEvalScript error (Premiere refused the call; a dialog may be open)';
    var tmp = resPath + '.tmp';
    try { fs.writeFileSync(tmp, String(res) + '\nseconds=' + ((Date.now() - t0) / 1000).toFixed(1)); fs.renameSync(tmp, resPath); } catch (e) {}
    try { fs.unlinkSync(runPath); } catch (e) {}
    busy = false; current = ''; heartbeat();
  });
}
function next() {
  if (busy) return;
  var files; try { files = fs.readdirSync(DIR).filter(function (f) { return /\.job$/.test(f); }).sort(); } catch (e) { return; }
  if (files.length) runJob(files[0]);
}
evalScript('app.version', function (v) { hostVersion = v; heartbeat(); });
heartbeat();
setInterval(heartbeat, 2000); setInterval(next, 300);
