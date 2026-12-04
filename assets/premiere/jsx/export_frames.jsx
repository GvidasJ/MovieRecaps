// MovieRecaps: export frames of a project's sequence as PNG (4 Dec 2026) -- Premiere's own picture of the timeline
// (clips, framing, captions), for the checks. FR = {project, sequence (name or ""), frames: [frame numbers at the
// sequence's rate], out: folder}. Also gives the text of every caption graphic it can read. Gives JSON.
(function () {
  var R = { ok: false, errors: [], files: [], texts: [] };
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
    for (q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(FR.project)) proj = app.projects[q];
    if (!proj) { app.openDocument(FR.project, true, true, true); for (q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(FR.project)) proj = app.projects[q]; }
    if (!proj) throw new Error('did not open');
    var seq = null;
    for (q = 0; q < proj.sequences.numSequences; q++) if (!FR.sequence || proj.sequences[q].name === FR.sequence) { seq = proj.sequences[q]; break; }
    if (!seq) throw new Error('no sequence');
    proj.activeSequence = seq;
    try { proj.openSequence(seq.sequenceID); } catch (e0) {}
    var tpf = Number(seq.getSettings().videoFrameRate.ticks);
    app.enableQE();
    var qs = qe.project.getActiveSequence();
    for (var k = 0; k < FR.frames.length; k++) {
      var t = new Time(); t.ticks = String(Math.round(FR.frames[k] * tpf));
      var tc = t.getFormatted(seq.getSettings().videoFrameRate, seq.getSettings().videoDisplayFormat);
      var f = FR.out.replace(/\\/g, '/') + '/frame_' + FR.frames[k];
      qs.exportFramePNG(tc, f);
      R.files.push(f + '.png');
    }
    if (FR.texts) {
      for (var v = 0; v < seq.videoTracks.numTracks; v++) {
        var tr = seq.videoTracks[v];
        for (var c = 0; c < tr.clips.numItems && c < FR.texts; c++) {
          var cl = tr.clips[c];
          for (var m = 0; m < cl.components.numItems; m++) {
            var cp = cl.components[m];
            for (var p = 0; p < cp.properties.numItems; p++) if (cp.properties[p].displayName === 'Source Text') {
              var val = ''; try { val = String(cp.properties[p].getValue()); } catch (e) { val = 'ERR ' + e; }
              R.texts.push(['V' + (v + 1), c, val]);
            }
          }
        }
      }
    }
    R.ok = true;
  } catch (e) { R.errors.push(e.toString() + ' (line ' + e.line + ')'); }
  return S(R);
})();
