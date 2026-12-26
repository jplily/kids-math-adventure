#!/usr/bin/env python3
"""
预生成中/英/日三语神经网络语音（Edge-TTS）并执行统一响度母带处理，
确保全站所有读题、提示、鼓励、贴纸、奖励均为母语级、圆润、音量一致的静态 MP3。
"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import edge_tts

BASE_DIR = Path(__file__).resolve().parent.parent
AUDIO_DIR = BASE_DIR / "audio"
MANIFEST_PATH = BASE_DIR / "audio_manifest.js"

# 每种语言选择最温柔、圆润、清晰的母语女声音色
LANG_PREFIX = {
    "zh": "",
    "en": "en_",
    "ja": "ja_",
}

JA_KO_MAP = {
    "1": "いっこ",
    "2": "にこ",
    "3": "さんこ",
    "4": "よんこ",
    "5": "ごこ",
    "6": "ろっこ",
    "7": "ななこ",
    "8": "はっこ",
    "9": "きゅうこ",
    "10": "じゅっこ",
    "11": "じゅういっこ",
    "12": "じゅうにこ",
    "13": "じゅうさんこ",
    "14": "じゅうよんこ",
    "15": "じゅうごこ",
    "16": "じゅうろっこ",
    "17": "じゅうななこ",
    "18": "じゅうはっこ",
    "19": "じゅうきゅうこ",
    "20": "にじゅっこ",
}

EXTRACT_JS = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = { window: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const I18N = ctx.window.I18N;

// 与 index.html 中 generateProblem() 完全一致的可达题库
const probs = new Map();
const add = (a, op, b) => probs.set(`${a}${op}${b}`, [a, op, b, op === '+' ? a + b : a - b]);
for (let a = 1; a <= 9; a++) for (let b = 1; b <= 10 - a; b++) add(a, '+', b);
for (let a = 2; a <= 10; a++) for (let b = 1; b <= a - 1; b++) add(a, '-', b);
for (let a = 11; a <= 18; a++) for (let b = 1; b <= 19 - a; b++) add(a, '+', b);
for (let a = 12; a <= 19; a++) for (let b = 1; b <= (a % 10); b++) add(a, '-', b);
for (let a = 6; a <= 9; a++) for (let b = 10 - a + 1; b <= 9; b++) add(a, '+', b);
for (let ans = 2; ans <= 9; ans++) {
  for (let b = 2; b <= 9; b++) {
    const a = ans + b;
    if (a >= 11 && a <= 18) add(a, '-', b);
  }
}

const out = {};
for (const lang of ['zh', 'en', 'ja']) {
  const t = I18N[lang];
  const texts = new Set();
  for (const [a, op, b, ans] of probs.values()) {
    texts.add(t.problemSpeech(a, op, b));
    if (op === '+') {
      if (a + b <= 10) texts.add(t.hintAddSimple(a, b));
      else if (a < 10 && b < 10) {
        const need = 10 - a;
        texts.add(t.hintAddCarry(a, need, b - need, ans));
      } else {
        const big = a >= 10 ? a : b;
        const small = a >= 10 ? b : a;
        const onesA = big - 10;
        texts.add(t.hintAddNoCarry(big, onesA, small, onesA + small, ans));
      }
    } else {
      if (a <= 10) texts.add(t.hintSubSimple(a, b));
      else {
        const onesA = a - 10;
        if (onesA >= b) texts.add(t.hintSubNoBorrow(a, onesA, b, onesA - b, ans));
        else texts.add(t.hintSubBorrow(a, b, 10 - b, onesA, ans));
      }
    }
  }
  for (const p of t.praises) texts.add(p);
  for (const p of (t.comboPraises || [])) texts.add(p);
  texts.add(t.encourageSpeech);
  if (t.sessionCompleteSpeech) texts.add(t.sessionCompleteSpeech);
  for (const st of Object.values(t.stickers)) {
    texts.add(t.rewardSpeech(st.name));
    texts.add(t.stickerSpeech(st.name, st.desc));
  }
  out[lang] = {
    voice: t.ttsVoice,
    rate: t.ttsRate,
    texts: Array.from(texts).map(s => String(s).trim()).filter(Boolean),
  };
}
console.log(JSON.stringify(out));
"""


def to_tts_text(text: str, lang: str) -> str:
    """将显示文本转换为更适合母语 TTS 准确朗读的文本（不改变 manifest 的 key）。"""
    s = text
    if lang == "en":
        s = s.replace("Make-10", "Make ten").replace("Break-10", "Break ten")
        s = re.sub(r"\s*\+\s*", " plus ", s)
        s = re.sub(r"\s*-\s*", " minus ", s)
        s = re.sub(r"\s*=\s*", " equals ", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        return s

    if lang == "ja":
        s = s.replace("一の位", "いちのくらい")
        s = s.replace("ひと掃き", "ひとはき")
        s = s.replace("算数好き", "さんすうずき")
        s = s.replace("応援", "おうえん")
        s = s.replace("：", "、")
        s = re.sub(r"(?<!\d)(\d+)こ", lambda m: JA_KO_MAP.get(m.group(1), m.group(0)), s)
        # 确保 4/7/9 在算式与提示中一律读作 よん / なな / きゅう
        s = re.sub(r"(?<!\d)4(?!\d)", "よん", s)
        s = re.sub(r"(?<!\d)7(?!\d)", "なな", s)
        s = re.sub(r"(?<!\d)9(?!\d)", "きゅう", s)
        return s

    if lang == "zh":
        # 实测 Edge-TTS Xiaoxiao 对中英文数字间空格已自动合并（时长 6.624s 完全一致），
        # 故不强行改动既有 232 条提示音频的 hash；仅兜底规范半角算符与多余空白。
        s = re.sub(r"\s*\+\s*", "加", s)
        s = re.sub(r"\s*=\s*", "等于", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        return s

    return s


def make_rel_path(lang: str, voice: str, rate: str, tts_text: str) -> str:
    digest = hashlib.sha256(f"{lang}|{voice}|{rate}|{tts_text}".encode("utf-8")).hexdigest()[:16]
    return f"audio/{LANG_PREFIX[lang]}{digest}.mp3"


def master_audio(raw_path: Path, dst_path: Path) -> None:
    """统一响度至 -17 LUFS（三语切换零音量突变）、轻柔淡入消除爆音。"""
    af = "highpass=f=60,loudnorm=I=-17:TP=-1.5:LRA=11,afade=t=in:st=0:d=0.008"
    tmp_out = dst_path.with_suffix(".tmp.mp3")
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(raw_path),
            "-af", af,
            "-ar", "24000", "-ac", "1",
            "-c:a", "libmp3lame", "-q:a", "5",
            str(tmp_out),
        ],
        check=True,
    )
    os.replace(tmp_out, dst_path)


def extract_items() -> dict:
    i18n_path = BASE_DIR / "i18n.js"
    out = subprocess.check_output(["node", "-e", EXTRACT_JS, str(i18n_path)], text=True)
    return json.loads(out)


async def synth_one(
    sem: asyncio.Semaphore,
    tmp_dir: Path,
    lang: str,
    voice: str,
    rate: str,
    display_text: str,
    dst_path: Path,
    stats: dict,
    total: int,
    skip_existing: bool,
) -> tuple[str, str]:
    rel = f"audio/{dst_path.name}"
    if skip_existing and dst_path.exists() and dst_path.stat().st_size > 1000:
        stats["skipped"] += 1
        stats["done"] += 1
        return display_text, rel

    tts_text = to_tts_text(display_text, lang)
    async with sem:
        last_err = None
        for attempt in range(4):
            raw_path = tmp_dir / f"{dst_path.stem}_{attempt}.mp3"
            try:
                comm = edge_tts.Communicate(text=tts_text, voice=voice, rate=rate)
                await comm.save(str(raw_path))
                if not raw_path.exists() or raw_path.stat().st_size < 500:
                    raise RuntimeError("Empty TTS output")
                await asyncio.to_thread(master_audio, raw_path, dst_path)
                raw_path.unlink(missing_ok=True)
                stats["generated"] += 1
                stats["done"] += 1
                if stats["done"] % 50 == 0 or stats["done"] == total:
                    elapsed = time.time() - stats["start"]
                    print(
                        f"[{stats['done']}/{total}] gen={stats['generated']} skip={stats['skipped']} "
                        f"elapsed={elapsed:.1f}s ({lang}: {display_text[:28]})",
                        flush=True,
                    )
                return display_text, rel
            except Exception as exc:
                last_err = exc
                raw_path.unlink(missing_ok=True)
                await asyncio.sleep(0.8 * (attempt + 1))

        raise RuntimeError(f"Failed [{lang}] {display_text!r} ({tts_text!r}): {last_err}")


async def main():
    args = set(sys.argv[1:])
    skip_existing = "--force" not in args
    only_langs = [a.split("=", 1)[1] for a in args if a.startswith("--lang=")]
    target_langs = only_langs if only_langs else ["zh", "en", "ja"]
    concurrency = 6
    for a in args:
        if a.startswith("--concurrency="):
            concurrency = max(1, int(a.split("=", 1)[1]))

    data = extract_items()
    AUDIO_DIR.mkdir(exist_ok=True)

    # 先检查跨语种 key 冲突
    seen = {}
    for lang in ["zh", "en", "ja"]:
        for t in data[lang]["texts"]:
            if t in seen:
                raise ValueError(f"Duplicate manifest key across {seen[t]} and {lang}: {t!r}")
            seen[t] = lang

    # 载入已有 manifest（支持断点续跑或单语种增量更新）
    manifest: dict[str, str] = {}
    if MANIFEST_PATH.exists() and only_langs:
        raw = MANIFEST_PATH.read_text(encoding="utf-8").strip()
        manifest = json.loads(raw.split("=", 1)[1].rstrip(";"))

    # 目标文件清单（用 tmp_dir 存原始未母带 mp3）
    jobs = []
    expected_files: set[str] = set()
    for lang in ["zh", "en", "ja"]:
        info = data[lang]
        voice, rate = info["voice"], info["rate"]
        for display_text in info["texts"]:
            tts_text = to_tts_text(display_text, lang)
            rel = make_rel_path(lang, voice, rate, tts_text)
            expected_files.add(Path(rel).name)
            if lang in target_langs:
                jobs.append((lang, voice, rate, display_text, BASE_DIR / rel))

    print(
        f"Planned {len(jobs)} clips for langs={target_langs} (concurrency={concurrency}, skip_existing={skip_existing})",
        flush=True,
    )
    for lang in target_langs:
        print(f"  - {lang}: {data[lang]['voice']} @ {data[lang]['rate']} ({len(data[lang]['texts'])} clips)", flush=True)

    sem = asyncio.Semaphore(concurrency)
    stats = {"done": 0, "generated": 0, "skipped": 0, "start": time.time()}

    with tempfile.TemporaryDirectory(prefix="kids_math_tts_") as td:
        tmp_dir = Path(td)
        tasks = [
            synth_one(sem, tmp_dir, lang, voice, rate, text, dst, stats, len(jobs), skip_existing)
            for (lang, voice, rate, text, dst) in jobs
        ]
        results = await asyncio.gather(*tasks)

    if not only_langs:
        manifest = {}
    for display_text, rel in results:
        manifest[display_text] = rel

    # 写入确定性排序的 audio_manifest.js
    ordered = {k: manifest[k] for k in sorted(manifest.keys())}
    MANIFEST_PATH.write_text(
        "window.AUDIO_MANIFEST = " + json.dumps(ordered, ensure_ascii=False, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )

    # 清理不再被引用的旧 MP3（仅全量构建时执行）
    removed = 0
    if not only_langs:
        for p in AUDIO_DIR.glob("*.mp3"):
            if p.name not in expected_files:
                p.unlink()
                removed += 1
        # 清理本地缓存，避免 server.py 误吐旧音色
        tts_cache = BASE_DIR / "tts_cache"
        if tts_cache.exists():
            for p in tts_cache.glob("*.mp3"):
                p.unlink()

    elapsed = time.time() - stats["start"]
    print(
        f"DONE in {elapsed:.1f}s | manifest={len(ordered)} keys | gen={stats['generated']} "
        f"skip={stats['skipped']} removed_old={removed}",
        flush=True,
    )


if __name__ == "__main__":
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is required for loudness mastering")
    asyncio.run(main())
