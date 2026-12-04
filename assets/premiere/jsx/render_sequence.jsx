// MovieRecaps: Premiere renders a project's sequence (4 Dec 2026): the checks compare what Premiere itself plays
// (picture, captions, titles, sound) with the competitor. RS = {project, sequence ("" = the first), preset (.epr),
// out (.mp4), from / to (frames at the sequence's rate; -1 = the whole sequence)}. The sequence's in / out points
// are put back as they were. Gives JSON.
(function () {
  var R = { ok: false, errors: [] };
  function S(v) {
    if (v === null || v === undefined) return 'null';
    if (typeof v === 'number') return isFinite(v) ? String(v) : 'null';
    if (typeof v === 'boolean') return v ? 'true' : 'false';
    if (typeof v === 'string') return '"' + v.replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\r/g, '\\r').replace(/\n/g, '\\n').replace(/\t/g, '\\t') + '"';
    var i, out = [];
    if (v instanceof Array) { for (i = 0; i < v.length; i++) out.push(S(v[i])); return '[' + out.join(',') + ']'; }
    for (i in v) if (v.hasOwnProperty(i)) out.push(S(i) + ':' + S(v[i]));
    return '{' + out.join(',') + '}';
  }
  function norm(p) { return String(p).replace(/\\/g, '/').toLowerCase(); }
  try {
    var proj = null, q;
    for (q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(RS.project)) proj = app.projects[q];
    if (!proj) { app.openDocument(RS.project, true, true, true); for (q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(RS.project)) proj = app.projects[q]; }
    if (!proj) throw new Error('did not open');
    var seq = null;
    for (q = 0; q < proj.sequences.numSequences; q++) if (!RS.sequence || proj.sequences[q].name === RS.sequence) { seq = proj.sequences[q]; break; }
    if (!seq) throw new Error('no sequence');
    var tpf = Number(seq.getSettings().videoFrameRate.ticks);
    var oldIn = seq.getInPointAsTime().ticks, oldOut = seq.getOutPointAsTime().ticks;
    if (RS.from >= 0) {
      var a = new Time(); a.ticks = String(Math.round(RS.from * tpf));
      var b = new Time(); b.ticks = String(Math.round(RS.to * tpf));
      seq.setInPoint(a.seconds); seq.setOutPoint(b.seconds);
    }
    var t0 = new Date().getTime();
    R.result = seq.exportAsMediaDirect(RS.out, RS.preset, 1);      // 1 = in to out
    R.seconds = (new Date().getTime() - t0) / 1000;
    var ia = new Time(); ia.ticks = oldIn; var ob = new Time(); ob.ticks = oldOut;
    seq.setInPoint(ia.seconds); seq.setOutPoint(ob.seconds);
    R.ok = new File(RS.out).exists && String(R.result).indexOf('Error:') !== 0;
    if (!R.ok) R.errors.push('no file was written');
  } catch (e) { R.errors.push(e.toString() + ' (line ' + e.line + ')'); }
  return S(R);
})();
