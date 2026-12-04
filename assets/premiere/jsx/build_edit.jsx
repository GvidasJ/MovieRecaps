// MovieRecaps: build an edit inside Premiere Pro from PLAN (4 Dec 2026, "build the Premiere project directly").
// PLAN is set by the job before this file is run (ppro_build.py): the project, the media, the sequence (size, fps),
// every clip of every track (start / end / in in frames of the sequence's rate, framing, opacity, blend, gain).
// No XML import: each file is imported, each clip placed with overwriteClip and then set to the exact tick.
// Gives a JSON text: what was built, read back from Premiere (every clip's start / end / in), and the errors.
(function () {
  var TPS = 254016000000;
  var R = { ok: false, log: [], errors: [], tracks: {} };
  function S(v) {                                   // a small JSON writer (ExtendScript has no JSON)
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
  var TPF = Math.round(TPS / PLAN.fps);
  function T(frames) { var t = new Time(); t.ticks = String(Math.round(frames * TPF)); return t; }
  function frames(t) { return Number(t.ticks) / TPF; }
  try {
    // 1. the project (opened when it is not open yet; others the user has open are left alone)
    var proj = null, i, k;
    function findProj() { for (var q = 0; q < app.projects.numProjects; q++) if (norm(app.projects[q].path) === norm(PLAN.project)) return app.projects[q]; return null; }
    proj = findProj();
    if (!proj) { app.openDocument(PLAN.project, true, true, true); proj = findProj(); }
    if (!proj) throw new Error('the project did not open: ' + PLAN.project);
    // 2. the media, into one bin
    var bin = null;
    for (i = 0; i < proj.rootItem.children.numItems; i++) { var c0 = proj.rootItem.children[i]; if (c0.type === ProjectItemType.BIN && c0.name === PLAN.bin) bin = c0; }
    if (!bin) bin = proj.rootItem.createBin(PLAN.bin);
    var want = [], have = {};
    function scan() { have = {}; for (var q = 0; q < bin.children.numItems; q++) { var it = bin.children[q]; try { have[norm(it.getMediaPath())] = it; } catch (e) {} } }
    scan();
    for (i = 0; i < PLAN.media.length; i++) if (!have[norm(PLAN.media[i].path)]) want.push(PLAN.media[i].path);
    if (want.length) { proj.importFiles(want, true, bin, false); scan(); }
    var items = {};
    for (i = 0; i < PLAN.media.length; i++) {
      var m = PLAN.media[i], it2 = have[norm(m.path)];
      if (!it2) throw new Error('not imported: ' + m.path);
      items[m.id] = it2;
    }
    // 3. the sequence: made from the first picture, then set to the plan's size and rate, emptied
    var seq = null;
    for (i = 0; i < proj.sequences.numSequences; i++) if (proj.sequences[i].name === PLAN.sequence) seq = proj.sequences[i];
    if (seq) throw new Error('the project has a sequence "' + PLAN.sequence + '" already');
    seq = proj.createNewSequenceFromClips(PLAN.sequence, [items[PLAN.first_video]], proj.rootItem);
    if (!seq) throw new Error('Premiere did not make the sequence');
    var st = seq.getSettings();
    st.videoFrameWidth = PLAN.width; st.videoFrameHeight = PLAN.height;
    var fr = new Time(); fr.ticks = String(TPF); st.videoFrameRate = fr;
    st.videoPixelAspectRatio = '1:1';
    if (PLAN.sample_rate) { var sr = new Time(); sr.ticks = String(Math.round(TPS / PLAN.sample_rate)); st.audioSampleRate = sr; }
    seq.setSettings(st);
    function clearTracks() {
      var tt, q;
      for (tt = 0; tt < seq.videoTracks.numTracks; tt++) for (q = seq.videoTracks[tt].clips.numItems - 1; q >= 0; q--) seq.videoTracks[tt].clips[q].remove(false, false);
      for (tt = 0; tt < seq.audioTracks.numTracks; tt++) for (q = seq.audioTracks[tt].clips.numItems - 1; q >= 0; q--) seq.audioTracks[tt].clips[q].remove(false, false);
    }
    clearTracks();
    app.project.activeSequence = seq;
    // enough tracks (QE: the only way to add tracks from a script)
    var needV = PLAN.video.length + (PLAN.extra_video || 0), needA = PLAN.audio.length;   // empty tracks on top: captions, titles
    if (seq.videoTracks.numTracks < needV || seq.audioTracks.numTracks < needA) {
      app.enableQE();
      var qs = qe.project.getActiveSequence();
      var addV = Math.max(0, needV - seq.videoTracks.numTracks), addA = Math.max(0, needA - seq.audioTracks.numTracks);
      qs.addTracks(addV, seq.videoTracks.numTracks, addA, 1, seq.audioTracks.numTracks, 0, 0);
    }
    // 4. the clips
    function comp(clip, name) { for (var q = 0; q < clip.components.numItems; q++) if (clip.components[q].displayName === name) return clip.components[q]; return null; }
    function prop(cp, name) { if (!cp) return null; for (var q = 0; q < cp.properties.numItems; q++) if (cp.properties[q].displayName === name) return cp.properties[q]; return null; }
    function placed(track, start) {
      for (var q = 0; q < track.clips.numItems; q++) if (Math.abs(frames(track.clips[q].start) - start) < 0.01) return track.clips[q];
      return null;
    }
    function place(track, c, isVideo) {
      var item = items[c.media];
      if (c.still) { item.clearInPoint(); item.clearOutPoint(); }
      else {
        item.setInPoint((c["in"] + 0.5) / PLAN.fps, 4);       // 4 Dec: type 1 (video) placed the clip at its in point
        item.setOutPoint((c["in"] + (c.end - c.start)) / PLAN.fps, 4);
      }
      track.overwriteClip(item, T(c.start));
      var ti = placed(track, c.start);
      if (!ti) { R.errors.push('not placed: ' + c.media + ' at ' + c.start); return null; }
      if (Math.abs(frames(ti.end) - c.end) > 0.001) ti.end = T(c.end);
      if (!c.still && Math.abs(frames(ti.inPoint) - c['in']) > 0.001) ti.inPoint = T(c['in']);
      if (!c.still && Math.abs(frames(ti.end) - c.end) > 0.001) ti.end = T(c.end);
      if (c.enabled === false) ti.disabled = true;
      return ti;
    }
    var v, a, n = 0;
    for (v = 0; v < PLAN.video.length; v++) {
      var vt = seq.videoTracks[v];
      for (k = 0; k < PLAN.video[v].length; k++) {
        var c = PLAN.video[v][k], ti = place(vt, c, true);
        if (!ti) continue; n++;
        var mo = comp(ti, 'Motion');
        if (c.scale !== undefined && c.scale !== null) prop(mo, 'Scale').setValue(c.scale, true);
        if (c.pos) prop(mo, 'Position').setValue([c.pos[0] / PLAN.width, c.pos[1] / PLAN.height], true);
        if (c.rotation) prop(mo, 'Rotation').setValue(c.rotation, true);
        var op = comp(ti, 'Opacity');
        if (c.opacity !== undefined && c.opacity !== null) prop(op, 'Opacity').setValue(c.opacity, true);
        if (c.blend !== undefined && c.blend !== null) prop(op, 'Blend Mode').setValue(c.blend, true);
      }
    }
    // a picture that has sound puts it on the audio tracks too: the plan's own audio replaces it
    for (a = 0; a < seq.audioTracks.numTracks; a++) for (k = seq.audioTracks[a].clips.numItems - 1; k >= 0; k--) seq.audioTracks[a].clips[k].remove(false, false);
    for (a = 0; a < PLAN.audio.length; a++) {
      var at = seq.audioTracks[a];
      for (k = 0; k < PLAN.audio[a].length; k++) {
        var ca = PLAN.audio[a][k], ta = place(at, ca, false);
        if (!ta) continue; n++;
        if (ca.level !== undefined && ca.level !== null && Math.abs(ca.level - 1) > 1e-6) {
          var lv = prop(comp(ta, 'Volume'), 'Level');
          if (lv) lv.setValue(ca.level * 0.17782794100389228, true);    // Premiere's Level: 1.0 = +15 dB
        }
      }
    }
    for (i = 0; i < PLAN.media.length; i++) { items[PLAN.media[i].id].clearInPoint(); items[PLAN.media[i].id].clearOutPoint(); }
    seq.setInPoint(0); seq.setOutPoint(T(PLAN.duration).seconds);
    // 5. read back
    function dump(tracks, key) {
      for (var t = 0; t < tracks.numTracks; t++) {
        var L = [];
        for (var q = 0; q < tracks[t].clips.numItems; q++) {
          var cl = tracks[t].clips[q];
          L.push([Math.round(frames(cl.start) * 1000) / 1000, Math.round(frames(cl.end) * 1000) / 1000, Math.round(frames(cl.inPoint) * 1000) / 1000, cl.name]);
        }
        R.tracks[key + (t + 1)] = L;
      }
    }
    dump(seq.videoTracks, 'V'); dump(seq.audioTracks, 'A');
    R.placed = n; R.sequence = seq.name; R.sequence_id = seq.sequenceID;
    if (PLAN.save) proj.save();
    R.ok = R.errors.length === 0;
  } catch (e) { R.errors.push(e.toString() + ' (line ' + e.line + ')'); }
  return S(R);
})();
