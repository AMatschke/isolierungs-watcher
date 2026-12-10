# Isolierungs-Watcher

Lokaler Agent (ohne Server-/Cloud-Kontakt), der ein Verzeichnis auf abgelegte PDFs
ueberwacht und diese nach Hinweisen zum Thema Isolierung durchsucht:
Art/Material, Dicke, Ausfuehrungsvorschriften (DIN/EN/MLAR/...), Ummantellung/Mantel,
Brandschutz-Klassifizierung und technische Kennwerte (lambda, WLG, Druckfestigkeit ...).

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install pymupdf pdfplumber pypdf rapidocr-onnxruntime opencv-python-headless
```

## Nutzung

```bash
mkdir arbeitsordner && cp /pfad/zu/pdfs/*.pdf arbeitsordner/
cd arbeitsordner
python3 /pfad/zu/insulation_watcher.py . --once   # Einmal-Scan
python3 /pfad/zu/insulation_watcher.py .          # dauerhaft ueberwachen
```

## Ausgabe (im ueberwachten Verzeichnis)

- `Isolierung_Zusammenfassung.md` – Report mit Zitaten (inkl. Seitenzahl) und strukturierten Daten
- `Isolierung_Zusammenfassung.json` – maschinenlesbar: Materialien, Dicken (mm), Normen, lambda_W_mK, WLG, Baustoffklasse, Druckfestigkeit, Temperatur, Ummantellung
- `.isolierung_watcher_state.json` – Merker fuer bereits verarbeitete PDFs

Scan-PDFs (Bild ohne Textschicht) werden automatisch per lokalem OCR (rapidocr) gelesen.

## Eigene Stichworte

Optional `keywords.json` ins ueberwachte Verzeichnis legen (siehe `keywords.json.example`):

```json
{ "Hersteller": ["rockwool", "kaiflex", "armacell"] }
```
