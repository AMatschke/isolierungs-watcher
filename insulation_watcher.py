#!/usr/bin/env python3
"""Lokaler Isolierungs-Watcher: ueberwacht ein Verzeichnis auf PDFs und
erstellt eine Zusammenfassung aller Hinweise zum Thema Isolierung.
Unterstuetzt Textextraktion (PyMuPDF + Tabellen), OCR-Fallback fuer Scans,
strukturierte JSON-Ausgabe und konfigurierbare keywords.json."""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime

try:
    import pymupdf
except ImportError:
    pymupdf = None
try:
    import pdfplumber
except ImportError:
    pdfplumber = None
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

STATE_FILE = ".isolierung_watcher_state.json"
SUMMARY_MD = "Isolierung_Zusammenfassung.md"
SUMMARY_JSON = "Isolierung_Zusammenfassung.json"
KEYWORDS_FILE = "keywords.json"
OCR_MIN_CHARS = 40

DEFAULT_CATEGORIES = {
    "Art / Material": [
        r"d[äa]mmung", r"d[äa]mmstoff", r"isolierung", r"isolier", r"insulation",
        r"mineralwolle", r"steinwolle", r"glaswolle", r"schafwolle",
        r"\beps\b", r"\bxps\b", r"polystyrol", r"polyurethan", r"\bpur\b",
        r"phenolharz", r"holzfaser", r"zellulose", r"kork", r"schaumglas",
        r"aerogel", r"hanf", r"flachs", r"perlite", r"kautschuk", r"kalziumsilikat",
    ],
    "Dicke / Masse": [
        r"dicke", r"schichtdicke", r"d[äa]mmdicke", r"isolierdicke",
        r"st[äa]rke", r"wanddicke", r"nennweite", r"\bdn\s?\d+", r"\bd\s?=",
        r"\b\d+(?:[.,]\d+)?\s*(?:mm|cm)\b",
    ],
    "Ausfuehrungsvorschriften": [
        r"\bdin\b", r"\ben\s?\d+", r"\biso\s?\d+", r"\bvdi\b", r"\bvde\b",
        r"mlar", r"\blar\b", r"richtlinie", r"arbeitsblatt",
        r"allgemeine bauaufsichtliche zulassung", r"abz", r"verlegeanleitung",
        r"verarbeitung", r"montage", r"ausf[üu]hrung", r"a\.a\.r\.d\.t",
        r"technische regeln", r"agbb", r"herstellervorschrift",
    ],
    "Ummantellung / Mantel": [
        r"ummantelung", r"ummantelt", r"ummanteln", r"mantel", r"mantelblech",
        r"kaschierung", r"beschichtung", r"aluminium", r"alu-", r"edelstahl",
        r"blech", r"schutzblech", r"verkleidung", r"oberfl[äa]chenschutz",
        r"armierung", r"gewebe", r"vlies", r"\bfolie\b", r"schrumpfschlauch", r"\bpvc\b",
    ],
    "Brandschutz / Klassifizierung": [
        r"brandschutz", r"baustoffklasse", r"feuerwiderstand", r"rauchentwicklung",
        r"nichtbrennbar", r"schwerentflammbar", r"normalentflammbar",
        r"\ba1\b", r"\ba2\b", r"\bb1\b", r"\bb2\b", r"\bs1\b",
        r"rauchklasse", r"tropfklasse", r"brandverhalten",
    ],
    "Technische Kennwerte": [
        r"w[äa]rmeleitf[äa]higkeit", r"lambda", r"λ", r"\bwlg\b", r"\bwls\b",
        r"w/\(m", r"w/mk", r"kg/m", r"druckfestigkeit", r"zugfestigkeit",
        r"temperaturbest", r"schmelzpunkt", r"sd-wert", r"diffusions",
        r"wasserdampf",
    ],
}

CANONICAL_MATERIALS = [
    (r"steinwolle", "Steinwolle"), (r"glaswolle", "Glaswolle"),
    (r"mineralwolle", "Mineralwolle"), (r"schafwolle", "Schafwolle"),
    (r"\beps\b|polystyrol-extrudiert|expandiertes polystyrol", "EPS"),
    (r"\bxps\b|extrudierter polystyrol", "XPS"),
    (r"polyurethan|\bpur\b", "Polyurethan (PUR)"), (r"phenolharz", "Phenolharz"),
    (r"holzfaser", "Holzfaser"), (r"zellulose", "Zellulose"), (r"kork", "Kork"),
    (r"schaumglas", "Schaumglas"), (r"aerogel", "Aerogel"), (r"kautschuk", "Kautschuk"),
    (r"hanf", "Hanf"), (r"flachs", "Flachs"), (r"perlite", "Perlite"),
    (r"kalziumsilikat", "Kalziumsilikat"),
    (r"kaiflex|armaflex|armaf lex", "Elastomer-Dämmung (Kaiflex/Armaflex)"),
]

DICKE_KEYWORDS = [
    r"dicke", r"schichtdicke", r"d[äa]mmdicke", r"isolierdicke",
    r"st[äa]rke", r"wanddicke", r"nennweite", r"\bdn\s?\d+",
]

MEASURE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:mm|cm|m\b|m²|m3|m³|kg/m³|W/\(m\s*[·.]?\s*K\)|W/mK|kPa|MPa|Pa|bar|°C|K)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
NORM_RE = re.compile(r"\b(DIN|EN|ISO|VDI|VDE|MLAR|LAR|AGW|DVGW)\s?-?\s?(\d[\d\-]*)", re.IGNORECASE)
BAUSTOFFKLASSE_RE = re.compile(r"\b(A1|A2|B1|B2|C[12]|s[123]d[012]|d[012])\b", re.IGNORECASE)

_ocr_engine = None


def get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


def load_categories(watch_dir):
    cats = {k: list(v) for k, v in DEFAULT_CATEGORIES.items()}
    path = os.path.join(watch_dir, KEYWORDS_FILE)
    source = "Standard"
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for cat, patterns in data.items():
                cats.setdefault(cat, [])
                cats[cat].extend(patterns)
            source = path
        except Exception as exc:
            print(f"[watcher] keywords.json nicht lesbar ({exc}) – nutze Standard", flush=True)
    return cats, source


def ocr_pdf(path):
    import numpy as np
    engine = get_ocr()
    pages = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc, start=1):
            pix = page.get_pixmap(dpi=200)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
            res, _ = engine(arr)
            text = " ".join(line[1] for line in res) if res else ""
            pages.append((i, text))
    return pages


def extract_tables(path):
    if pdfplumber is None:
        return {}
    tables = {}
    try:
        with pdfplumber.open(path) as pdf:
            for i, page in enumerate(pdf.pages, start=1):
                for table in page.extract_tables():
                    rows = [" | ".join(str(c or "").replace("\n", " ") for c in row) for row in table]
                    if rows:
                        tables.setdefault(i, []).extend(rows)
    except Exception:
        pass
    return tables


def extract_pdf_text(path):
    pages = []
    method = "pymupdf"
    if pymupdf is not None:
        try:
            with pymupdf.open(path) as doc:
                for i, page in enumerate(doc, start=1):
                    pages.append((i, page.get_text("text") or ""))
        except Exception:
            pages = []
    if not pages and PdfReader is not None:
        try:
            reader = PdfReader(path)
            method = "pypdf"
            for i, page in enumerate(reader.pages, start=1):
                try:
                    pages.append((i, page.extract_text() or ""))
                except Exception:
                    pages.append((i, ""))
        except Exception as exc:
            return None, f"PDF nicht lesbar: {exc}", False
    if not pages:
        return None, "PDF nicht lesbar (kein Parser verfuegbar)", False

    tables = extract_tables(path)
    for idx, (pno, text) in enumerate(pages):
        if pno in tables:
            pages[idx] = (pno, text + "\n" + "\n".join(tables[pno]))

    total = sum(len(t) for _, t in pages)
    used_ocr = False
    if total < OCR_MIN_CHARS and pymupdf is not None:
        try:
            ocr_pages = ocr_pdf(path)
            ocr_total = sum(len(t) for _, t in ocr_pages)
            if ocr_total > total:
                pages = ocr_pages
                used_ocr = True
                method = "ocr"
        except Exception as exc:
            return pages, f"OCR nicht verfuegbar: {exc}", False
    return pages, method, used_ocr


def pattern_matches(pattern, low, low_nospace):
    if re.search(pattern, low):
        return True
    if "\\b" in pattern or "\\s" in pattern:
        return False
    return re.search(pattern, low_nospace) is not None


def all_sentences(pages):
    for page_no, text in pages:
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        for sentence in SENTENCE_SPLIT_RE.split(text):
            sentence = sentence.strip()
            if len(sentence) >= 12:
                yield page_no, sentence


def find_hits(pages, categories):
    findings = {cat: [] for cat in categories}
    measures = []
    for page_no, sentence in all_sentences(pages):
        low = sentence.lower()
        low_nospace = re.sub(r"\s+", "", low)
        for cat, patterns in categories.items():
            if any(pattern_matches(p, low, low_nospace) for p in patterns):
                entry = f"(S. {page_no}) {sentence}"
                if entry not in findings[cat]:
                    findings[cat].append(entry)
        for m in MEASURE_RE.finditer(sentence):
            measures.append(f"(S. {page_no}) {m.group(0)}")
    return findings, measures


def to_float(numstr):
    try:
        return float(numstr.replace(",", "."))
    except ValueError:
        return None


def extract_structured(pages, categories):
    full_text = " ".join(t for _, t in pages)
    sents = list(all_sentences(pages))
    result = {
        "materialien": [],
        "dicke_mm": [],
        "ummantellung": [],
        "normen": [],
        "lambda_W_mK": None,
        "wlg": None,
        "baustoffklasse": [],
        "druckfestigkeit_MPa": None,
        "temperatur_C": None,
    }
    for pattern, canon in CANONICAL_MATERIALS:
        if re.search(pattern, full_text, re.IGNORECASE) and canon not in result["materialien"]:
            result["materialien"].append(canon)
    for page_no, sentence in sents:
        low = sentence.lower()
        low_nospace = re.sub(r"\s+", "", low)
        if any(pattern_matches(p, low, low_nospace) for p in DICKE_KEYWORDS):
            for m in re.finditer(r"\b(\d+(?:[.,]\d+)?)\s*(mm|cm)\b", sentence, re.IGNORECASE):
                val = to_float(m.group(1))
                if val is None:
                    continue
                if m.group(2).lower() == "cm":
                    val *= 10
                if val not in result["dicke_mm"]:
                    result["dicke_mm"].append(val)
    for norm in NORM_RE.finditer(full_text):
        entry = f"{norm.group(1).upper()} {norm.group(2)}"
        if entry not in result["normen"]:
            result["normen"].append(entry)
    for page_no, sentence in sents:
        low = sentence.lower()
        if re.search(r"lambda|λ|w[äa]rmeleitf[äa]higkeit", low):
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*W/\(m", sentence, re.IGNORECASE)
            if m and result["lambda_W_mK"] is None:
                result["lambda_W_mK"] = to_float(m.group(1))
            m = re.search(r"\bwlg\s?(\d+)", low)
            if m and result["wlg"] is None:
                result["wlg"] = m.group(1)
        if re.search(r"druckfestigkeit", low):
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*MPa", sentence, re.IGNORECASE)
            if m and result["druckfestigkeit_MPa"] is None:
                result["druckfestigkeit_MPa"] = to_float(m.group(1))
        if re.search(r"temperaturbest", low):
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*°C", sentence, re.IGNORECASE)
            if m and result["temperatur_C"] is None:
                result["temperatur_C"] = to_float(m.group(1))
        if re.search(r"baustoffklasse|brandverhalten|nichtbrennbar|schwerentflammbar", low):
            for bk in BAUSTOFFKLASSE_RE.findall(sentence):
                bk = bk.upper()
                if bk not in result["baustoffklasse"]:
                    result["baustoffklasse"].append(bk)
    umm = categories.get("Ummantellung / Mantel", [])
    for page_no, sentence in sents:
        low = sentence.lower()
        low_nospace = re.sub(r"\s+", "", low)
        if any(pattern_matches(p, low, low_nospace) for p in umm):
            entry = f"(S. {page_no}) {sentence}"
            if entry not in result["ummantellung"]:
                result["ummantellung"].append(entry)
    result["dicke_mm"] = sorted(result["dicke_mm"])
    return result


def process_pdf(path, categories):
    pages, method, used_ocr = extract_pdf_text(path)
    if pages is None:
        return {"error": method, "pages": 0, "method": "fehler"}
    findings, measures = find_hits(pages, categories)
    structured = extract_structured(pages, categories)
    return {
        "pages": len(pages),
        "method": method,
        "ocr": used_ocr,
        "findings": findings,
        "measures": measures,
        "structured": structured,
    }


def render_summary_md(results):
    lines = [
        "# Isolierung – Zusammenfassung",
        "",
        f"Erstellt am: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Ausgewertete PDFs: {len(results)}",
        "",
    ]
    for name in sorted(results):
        data = results[name]
        lines.append(f"## {name}")
        lines.append("")
        if data.get("error"):
            lines.append(f"> Hinweis: {data['error']}")
            lines.append("")
        if data.get("pages") is not None:
            extra = " (OCR)" if data.get("ocr") else ""
            lines.append(f"Seiten: {data['pages']}, Extraktion: {data.get('method', '?')}{extra}")
            lines.append("")
        st = data.get("structured") or {}
        if st:
            lines.append("### Strukturierte Daten")
            if st.get("materialien"):
                lines.append(f"- Materialien: {', '.join(st['materialien'])}")
            if st.get("dicke_mm"):
                lines.append(f"- Dicken: {', '.join(f'{d:g} mm' for d in st['dicke_mm'])}")
            if st.get("normen"):
                lines.append(f"- Normen/Vorschriften: {', '.join(st['normen'])}")
            if st.get("lambda_W_mK") is not None:
                lines.append(f"- λ: {st['lambda_W_mK']} W/(m·K)")
            if st.get("wlg"):
                lines.append(f"- WLG: {st['wlg']}")
            if st.get("baustoffklasse"):
                lines.append(f"- Baustoffklasse: {', '.join(st['baustoffklasse'])}")
            if st.get("druckfestigkeit_MPa") is not None:
                lines.append(f"- Druckfestigkeit: {st['druckfestigkeit_MPa']} MPa")
            if st.get("temperatur_C") is not None:
                lines.append(f"- Temperaturbeständig bis: {st['temperatur_C']} °C")
            if st.get("ummantellung"):
                lines.append("- Ummantellung:")
                for u in st["ummantellung"][:5]:
                    lines.append(f"  - {u}")
            lines.append("")
        findings = data.get("findings") or {}
        any_hit = any(findings.values())
        for cat, entries in findings.items():
            if entries:
                lines.append(f"### {cat}")
                for e in entries[:40]:
                    lines.append(f"- {e}")
                if len(entries) > 40:
                    lines.append(f"- … und {len(entries) - 40} weitere Treffer")
                lines.append("")
        if data.get("measures"):
            lines.append("### Gefundene Maße / Kennwerte")
            for m in data["measures"][:40]:
                lines.append(f"- {m}")
            lines.append("")
        if not any_hit and not data.get("error"):
            lines.append("Keine Hinweise auf Isolierung gefunden.")
            lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def render_summary_json(results):
    return {
        "erstellt_am": datetime.now().isoformat(timespec="seconds"),
        "pdfs": {name: results[name] for name in sorted(results)},
    }


def load_state(watch_dir):
    path = os.path.join(watch_dir, STATE_FILE)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return {"files": {}}


def save_state(watch_dir, state):
    tmp = os.path.join(watch_dir, STATE_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(watch_dir, STATE_FILE))


def write_text_atomic(watch_dir, name, text):
    tmp = os.path.join(watch_dir, name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, os.path.join(watch_dir, name))


def scan_once(watch_dir):
    categories, kw_source = load_categories(watch_dir)
    state = load_state(watch_dir)
    changed = False
    for name in sorted(os.listdir(watch_dir)):
        if not name.lower().endswith(".pdf"):
            continue
        full = os.path.join(watch_dir, name)
        if not os.path.isfile(full):
            continue
        st = os.stat(full)
        sig = {"size": st.st_size, "mtime": st.st_mtime}
        prev = state["files"].get(name)
        if prev and prev.get("size") == sig["size"] and prev.get("mtime") == sig["mtime"]:
            continue
        if prev is None:
            time.sleep(0.2)
            if os.stat(full).st_size != st.st_size:
                continue
        print(f"[watcher] verarbeite: {name}", flush=True)
        result = process_pdf(full, categories)
        result["size"] = sig["size"]
        result["mtime"] = sig["mtime"]
        state["files"][name] = result
        changed = True
    if changed or not os.path.exists(os.path.join(watch_dir, SUMMARY_MD)):
        save_state(watch_dir, state)
        results = {k: v for k, v in state["files"].items()}
        write_text_atomic(watch_dir, SUMMARY_MD, render_summary_md(results))
        write_text_atomic(watch_dir, SUMMARY_JSON, json.dumps(render_summary_json(results), ensure_ascii=False, indent=2))
        print(f"[watcher] Zusammenfassung aktualisiert: {SUMMARY_MD}, {SUMMARY_JSON} (Keywords: {kw_source})", flush=True)
    return changed


def main():
    parser = argparse.ArgumentParser(description="Lokaler Isolierungs-Watcher fuer PDFs")
    parser.add_argument("verzeichnis", nargs="?", default=os.getcwd(),
                        help="zu ueberwachendes Verzeichnis (Standard: aktuelles Verzeichnis)")
    parser.add_argument("--interval", type=float, default=2.0, help="Pruefintervall in Sekunden")
    parser.add_argument("--once", action="store_true", help="nur einmal scannen und beenden")
    args = parser.parse_args()

    watch_dir = os.path.abspath(args.verzeichnis)
    if not os.path.isdir(watch_dir):
        print(f"Verzeichnis nicht gefunden: {watch_dir}", file=sys.stderr)
        sys.exit(1)
    if pymupdf is None and PdfReader is None:
        print("Warnung: weder pymupdf noch pypdf installiert – Text kann nicht extrahiert werden.", file=sys.stderr)

    print(f"[watcher] ueberwache: {watch_dir} (Intervall {args.interval}s)", flush=True)
    if args.once:
        scan_once(watch_dir)
        return
    try:
        while True:
            scan_once(watch_dir)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("[watcher] beendet.", flush=True)


if __name__ == "__main__":
    main()
