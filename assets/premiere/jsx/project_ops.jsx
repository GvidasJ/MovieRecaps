// MovieRecaps: open / close / read back a project (4 Dec 2026). OPS = {op: "open"|"close"|"read", project: path}.
// "read": every clip of every track of the project's sequences (start / end / in in frames of the sequence, name),
// the media that is offline. Gives JSON.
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
  function find() { for (var q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(OPS.project)) return app.projects[q]; return null; }
  try {
    var proj = find();
    R.open_projects = app.projects.numProjects;
    if (OPS.op === 'open') {
      if (!proj) { app.openDocument(OPS.project, true, true, true); proj = find(); }
      R.ok = !!proj;
      if (!proj) R.errors.push('did not open');
    } else if (OPS.op === 'close') {
      if (proj) { if (OPS.save) proj.save(); proj.closeDocument(false, false); }
      R.ok = !find();
    } else if (OPS.op === 'read') {
      if (!proj) { app.openDocument(OPS.project, true, true, true); proj = find(); }
      if (!proj) throw new Error('did not open');
      R.sequences = [];
      for (var s = 0; s < proj.sequences.numSequences; s++) {
        var seq = proj.sequences[s], st = seq.getSettings(), tpf = Number(st.videoFrameRate.ticks), T = {};
        var D = { name: seq.name, width: st.videoFrameWidth, height: st.videoFrameHeight, frame_ticks: tpf, tracks: T };
        var kinds = [['V', seq.videoTracks], ['A', seq.audioTracks]];
        for (var k = 0; k < 2; k++) for (var t = 0; t < kinds[k][1].numTracks; t++) {
          var L = [], tr = kinds[k][1][t];
          for (var c = 0; c < tr.clips.numItems; c++) {
            var cl = tr.clips[c], row = [Math.round(Number(cl.start.ticks) / tpf * 1000) / 1000, Math.round(Number(cl.end.ticks) / tpf * 1000) / 1000, Math.round(Number(cl.inPoint.ticks) / tpf * 1000) / 1000, cl.name];
            var path = ''; try { if (cl.projectItem) path = cl.projectItem.getMediaPath(); } catch (e) {}
            row.push(path);
            L.push(row);
          }
          T[kinds[k][0] + (t + 1)] = L;
        }
        R.sequences.push(D);
      }
      R.offline = [];
      function walk(b) { for (var q = 0; q < b.children.numItems; q++) { var it = b.children[q]; if (it.type === ProjectItemType.BIN) walk(it); else { try { if (it.isOffline()) R.offline.push(it.name); } catch (e) {} } } }
      walk(proj.rootItem);
      R.ok = true;
    }
  } catch (e) { R.errors.push(e.toString() + ' (line ' + e.line + ')'); }
  return S(R);
})();
