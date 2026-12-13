"""
make.py - CARTOON FILM: the check step and the render.

    python make.py check  --project FOLDER            sheets to read: export/check/contact.jpg, clip_NN.jpg, check.txt
                                                      (+ a film.json to fill in, if there is none)
    python make.py render --project FOLDER            the film: export/<folder>.mp4 + proof sheets + reports
          [--film film.json] [--out export] [--stills-only] [--no-sound] [--offline]

The user folder: script.txt (one narration line per line), voice/ (one audio file), pictures/, clips/, music/
(optional), sounds/ (story sounds land here), film.json (the shot list). Progress goes to export/render.log with
STARTED / NOTE / DONE / ERROR lines.
"""
import os, sys, json, time, hashlib, argparse, subprocess, shutil, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from base import Stop, say, load_json_loose, save_json, AUDIO_EXT, ffmpeg_exe, run
import media as M

LOG = None


def log(kind, msg):
    line = '%s %s %s' % (time.strftime('%H:%M:%S'), kind, msg)
    say(line)
    if LOG:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')


def read_script(project):
    p = os.path.join(project, 'script.txt')
    if not os.path.isfile(p):
        raise Stop('script.txt is missing: put the narration in it, one line per line.')
    import words as WD
    lines = WD.read_lines(p)
    if not lines:
        raise Stop('script.txt is empty.')
    return p, lines


def find_voice(project):
    d = os.path.join(project, 'voice')
    fs = sorted((f for f in os.listdir(d) if f.lower().endswith(AUDIO_EXT)), key=str.lower) if os.path.isdir(d) else []
    own = [f for f in fs if f.lower() != 'free-voice.mp3']
    if own:                                    # the user's own recording always wins over the free voice
        return os.path.join(d, own[0])
    # no narration of the user's own: the free voice from script.txt (made again only when the script, the voice
    # or its speed changed; free-voice.txt remembers what it was made from)
    import voice as VC
    _, lines = read_script(project)
    fj = os.path.join(project, 'film.json')
    film = load_json_loose(fj) if os.path.isfile(fj) else {}
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, 'free-voice.mp3')
    side = os.path.join(d, 'free-voice.txt')
    made_from = json.dumps({'lines': lines, 'voice': film.get('voice'), 'rate': film.get('voice_rate')}, ensure_ascii=False)
    if os.path.isfile(out) and os.path.isfile(side) and open(side, encoding='utf-8').read() == made_from:
        return out
    log('NOTE', 'voice/ has no recording of yours: making the free voice from script.txt')
    VC.make_voice(lines, out, film.get('voice'), film.get('voice_rate'))
    open(side, 'w', encoding='utf-8').write(made_from)
    return out


# ============================================================================ word times
def get_words(project, work, script, lines, voice):
    """Word times (voice seconds) for every script word: faster-whisper (aligned to the script), else pauses."""
    st = os.stat(voice)
    key = hashlib.sha1(('%d-%d|' % (st.st_size, int(st.st_mtime)) + '\n'.join(lines)).encode('utf-8')).hexdigest()[:16]
    cache = os.path.join(work, 'words.json')
    if os.path.isfile(cache):
        try:
            d = json.load(open(cache, encoding='utf-8'))
            if d.get('key') == key:
                return d['words'], d['info']
        except (ValueError, KeyError):
            pass
    py = os.environ.get('CARTOON_WHISPER_PY') or sys.executable
    t0 = time.time()
    log('NOTE', 'finding the word times in the voice (speech model, about 1-3 minutes the first time)')
    env = dict(os.environ, PYTHONUTF8='1')
    r = subprocess.run([py, '-I', os.path.join(HERE, 'words.py'), '--script', script, '--voice', voice, '--out', cache] +
                       ([] if os.environ.get('CARTOON_OFFLINE') else ['--allow-download']),
                       capture_output=True, text=True, encoding='utf-8', errors='replace', env=env)
    if r.returncode == 0 and os.path.isfile(cache):
        d = json.load(open(cache, encoding='utf-8'))
        d['key'] = key
        save_json(cache, d)
        log('NOTE', 'word times: %s (%d of %d script words heard, %.0f s)' % (
            d['info']['method'], d['info'].get('matched', 0), d['info']['script'], time.time() - t0))
        return d['words'], d['info']
    log('NOTE', 'the speech model did not run (%s); word times come from the pauses in the voice instead'
        % (r.stderr.strip().splitlines()[-1][:160] if r.stderr.strip() else 'no output'))
    import words as WD
    words, info = WD.pause_times(lines, voice)
    save_json(cache, {'key': key, 'info': info, 'words': words})
    return words, info


# ============================================================================ media analysis
ANALYSIS_V = 3          # bump when text_bands / ink_map / analyse_clip change, so old caches are redone


def analyse(items, work):
    cache_p = os.path.join(work, 'analysis.json')
    cache = {}
    if os.path.isfile(cache_p):
        try:
            cache = json.load(open(cache_p, encoding='utf-8'))
        except ValueError:
            cache = {}
    pics = [x for x in items if x['kind'] == 'picture']
    out = {}
    for it in items:
        c = cache.get(it['file'])
        if not (c and c.get('key') == it['key'] and c.get('v') == ANALYSIS_V):
            if it['kind'] == 'picture':
                c = {'key': it['key'], 'text': M.text_bands(it['path']), 'ink': M.ink_map(it['path'])}
            else:
                c = M.analyse_clip(it['path'], it['duration'])
                sp, score = M.source_picture(it, pics, c.get('lead_still', 0.0))
                c.update(key=it['key'], source_file=sp['file'] if sp else None, source_score=score)
            c['v'] = ANALYSIS_V
        out[it['file']] = c
    save_json(cache_p, out)
    by_file = {x['file']: x['n'] for x in items}
    for f, c in out.items():
        c['source'] = by_file.get(c.get('source_file'))
    return out


def film_template(lines, items):
    L = ['{', '  "mood": "tension",          // music: tension | calm | uplifting | none',
         '  "shots": [                   // one or more per line; "file" = the number on contact.jpg']
    for i, t in enumerate(lines):
        L.append('    {"line": %d, "file": null},   // %s' % (i + 1, t[:70]))
    L += ['  ]', '}']
    return '\n'.join(L) + '\n'


# ============================================================================ steps
def do_check(project, out):
    import sheets as S
    work = os.path.join(project, '.work')
    chk = os.path.join(out, 'check')
    os.makedirs(chk, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    script, lines = read_script(project)
    voice = find_voice(project)
    items = M.list_media(project)
    if not items:
        raise Stop('pictures/ and clips/ are empty.')
    an = analyse(items, work)
    words, winfo = get_words(project, work, script, lines, voice)
    S.contact_sheet(items, an, os.path.join(chk, 'contact.jpg'))
    rep = ['CHECK  %d lines, %d pictures, %d clips; word times: %s' % (
        len(lines), sum(1 for x in items if x['kind'] == 'picture'), sum(1 for x in items if x['kind'] == 'clip'),
        winfo.get('method')), '']
    for it in items:
        c = an[it['file']]
        if it['kind'] == 'picture':
            rep.append('%2d picture %s%s' % (it['n'], it['file'], ('   BIG TEXT at %s (kept whole)' % c['text']) if c['text'] else ''))
        else:
            S.clip_sheet(it, c, [], os.path.join(chk, 'clip_%02d.jpg' % it['n']))
            rep.append('%2d clip    %s  %.2f s; made from picture %s; code flags: %s; passing (code): %s' % (
                it['n'], it['file'], it['duration'], c.get('source') or '-',
                ', '.join('%s %.2f-%.2f' % (f['kind'], f['t0'], f['t1']) for f in c['flags']) or 'none',
                ', '.join('%.2f-%.2f' % tuple(p) for p in c['passing']) or 'none'))
    fj0 = os.path.join(project, 'film.json')
    if os.path.isfile(fj0):
        try:
            f0 = load_json_loose(fj0)
            rep += ['', 'film.json shots (each needs the number of its picture or clip from contact.jpg):']
            for e in f0.get('shots') or []:
                it = M.find_item(items, e.get('file'))
                rep.append('  line %-3s %-8s -> %s' % (e.get('line'), e.get('file'),
                                                     ('#%d %s%s' % (it['n'], it['file'], '' if str(e.get('file')).strip().isdigit() else ' (matched by name)')) if it
                                                     else 'NEEDS A NUMBER'))
        except Exception as ex:
            rep += ['', 'film.json could not be read: %s' % ex]
    rep += ['', 'lines:'] + ['%2d  %s' % (i + 1, t) for i, t in enumerate(lines)]
    open(os.path.join(chk, 'check.txt'), 'w', encoding='utf-8').write('\n'.join(rep) + '\n')
    fj = os.path.join(project, 'film.json')
    if not os.path.isfile(fj):
        open(fj, 'w', encoding='utf-8').write(film_template(lines, items))
        log('NOTE', 'film.json written with one empty shot per line: fill in "file" from contact.jpg')
    log('DONE', 'check: read %s' % chk)


def review_gaps(film, items):
    """The render refuses to start until film.json names a file for every shot and has a "clips" entry for every
    clip it uses (seconds read off export/check/clip_NN.jpg, or "auto" for the code's own choice)."""
    shots = film.get('shots') or []
    bad, used = [], []
    for e in shots:
        it = M.find_item(items, e.get('file'))
        if it is None:
            bad.append('line %s: "%s"' % (e.get('line'), e.get('file')))
        elif it['kind'] == 'clip' and it['n'] not in used:
            used.append(it['n'])
    if not shots:
        return 'film.json has no shots. Open export/check/contact.jpg and write one shot per line (REVIEW.md step 1).'
    if bad:
        return ('film.json: these shots name no file in pictures/ or clips/: %s. Open export/check/contact.jpg and '
                'write the number of the matching picture or clip (REVIEW.md step 1).' % '; '.join(bad[:8]))
    cl = {str(k).strip().lower() for k in (film.get('clips') or {})}
    miss = []
    for n in used:
        it = next(x for x in items if x['n'] == n)
        if not ({str(n), it['file'].lower(), it['file'].rsplit('.', 1)[0].lower()} & cl):
            miss.append(n)
    if miss:
        return ('film.json has no clean seconds for clip%s %s. Open export/check/clip_%02d.jpg%s, find the broken '
                'frames and write the seconds to use, e.g. "clips": {"%d": "0.5-3.0"} (REVIEW.md step 2). Write "auto" '
                'only if every frame is clean.' % ('s' if len(miss) > 1 else '', ', '.join(map(str, miss)), miss[0],
                                                    ' (and the others)' if len(miss) > 1 else '', miss[0]))
    return None


def do_render(project, out, film_path, stills_only=False, no_sound=False, allow_defaults=False):
    import plan as P, render as R, sheets as S, sound as SD
    t_all = time.time()
    work = os.path.join(project, '.work')
    os.makedirs(work, exist_ok=True)
    sh_dir = os.path.join(out, 'sheets')
    os.makedirs(sh_dir, exist_ok=True)
    script, lines = read_script(project)
    voice = find_voice(project)
    items = M.list_media(project)
    an = analyse(items, work)
    words, winfo = get_words(project, work, script, lines, voice)
    if not os.path.isfile(film_path):
        raise Stop('film.json is missing: run the check step first and fill it in.')
    film = load_json_loose(film_path)
    gate = review_gaps(film, items)
    if gate and not allow_defaults:
        raise Stop(gate)
    plan = P.make_plan(words, items, an, film, len(lines))
    plan['word_method'] = winfo.get('method')
    for n in plan['notes']:
        log('NOTE', n)
    txt = P.report(plan)
    open(os.path.join(out, 'plan.txt'), 'w', encoding='utf-8').write(txt + '\n')
    save_json(os.path.join(out, 'plan.json'), plan)
    R.stills(plan, os.path.join(sh_dir, 'stills.jpg'))
    log('NOTE', 'plan: %d shots, %.2f s; plan.txt and sheets/stills.jpg written' % (len(plan['shots']), plan['end']))
    if stills_only:
        log('DONE', 'stills only: %s' % os.path.join(sh_dir, 'stills.jpg'))
        return plan
    pic = os.path.join(work, 'picture.mp4')

    def prog(k, n, f, total):
        if k % 5 == 0 or k == n:
            log('NOTE', 'picture: shot %d of %d (%d%%)' % (k, n, int(100 * f / max(1, total))))
    secs, nfr = R.render(plan, pic, prog)
    log('NOTE', 'picture done: %d frames in %.0f s' % (nfr, secs))
    name = os.path.basename(os.path.normpath(project)) or 'film'
    final = os.path.join(out, name + '.mp4')
    rep, credits = None, None
    if no_sound:
        shutil.copyfile(pic, final)
    else:
        mix, rep, credits, notes = SD.soundtrack(project, plan, film, voice, work)
        for n in notes:
            log('NOTE', n)
        run([ffmpeg_exe(), '-v', 'error', '-y', '-i', pic, '-i', mix, '-map', '0:v', '-map', '1:a', '-c', 'copy',
             '-shortest', '-movflags', '+faststart', final], 'joining picture and sound')
        fin = SD.final_checks(final)
        rep['final'] = fin
        open(os.path.join(out, 'sound_report.txt'), 'w', encoding='utf-8').write(SD.report_text(rep, fin) + '\n')
        save_json(os.path.join(out, 'sound_report.json'), rep)
        open(os.path.join(out, 'CREDITS.txt'), 'w', encoding='utf-8').write('\n'.join(credits) + '\n')
        S.cues_sheet(final, rep, os.path.join(sh_dir, 'cues.jpg'))
        log('NOTE', 'sound: %.1f LUFS, true peak %.1f dBTP (mono %.1f / %.1f)' % (fin['I'], fin['TP'], fin['mono_I'], fin['mono_TP']))
    # proof sheets
    S.shots_sheet(final, plan, os.path.join(sh_dir, 'shots.jpg'))
    S.seams_sheet(final, plan, os.path.join(sh_dir, 'seams.jpg'))
    used = {}
    for s in plan['shots']:
        if s['kind'] == 'clip':
            used.setdefault(s['n'], []).append(s['src'])
    for it in items:
        if it['kind'] == 'clip':
            S.clip_sheet(it, an[it['file']], used.get(it['n'], []), os.path.join(sh_dir, 'clip_%02d.jpg' % it['n']))
    save_json(os.path.join(out, 'plan.json'), plan)
    open(os.path.join(out, 'plan.txt'), 'w', encoding='utf-8').write(P.report(plan) + '\n')
    log('DONE', '%s (%.0f s; picture %.0f s)' % (final, time.time() - t_all, secs))
    return plan


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument('step', choices=['check', 'render'])
    ap.add_argument('--project', required=True)
    ap.add_argument('--film', default=None)
    ap.add_argument('--out', default=None)
    ap.add_argument('--stills-only', action='store_true')
    ap.add_argument('--no-sound', action='store_true')
    ap.add_argument('--offline', action='store_true')
    ap.add_argument('--allow-defaults', action='store_true', help='tests only: render without the clip review')
    a = ap.parse_args()
    if a.offline:
        os.environ['CARTOON_OFFLINE'] = '1'
    project = os.path.abspath(a.project)
    out = os.path.abspath(a.out) if a.out else os.path.join(project, 'export')
    os.makedirs(out, exist_ok=True)
    LOG = os.path.join(out, 'render.log')
    log('STARTED', '%s %s' % (a.step, project))
    try:
        if a.step == 'check':
            do_check(project, out)
        else:
            do_render(project, out, os.path.abspath(a.film) if a.film else os.path.join(project, 'film.json'),
                      a.stills_only, a.no_sound, a.allow_defaults)
    except Stop as e:
        log('ERROR', str(e))
        sys.exit(2)
    except Exception as e:
        log('ERROR', '%s: %s' % (type(e).__name__, e))
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(traceback.format_exc())
        sys.exit(1)


if __name__ == '__main__':
    main()
