# Lookup

A fast desktop app for searching a textbook and slide PDFs during an exam.
<img width="1360" height="699" alt="image" src="https://github.com/user-attachments/assets/28d8c3ba-31d6-4e7e-b2c6-2637c9b10b20" />


## Download

`Lookup-Windows.zip` is the Windows app, version 1.6.0. It runs on 64-bit Windows 10 and Windows 11. Download it from the [releases page](https://github.com/sbf-developer/lookup-pdf-search/releases), unzip it, and open `Lookup.exe`.

Windows may say it protected your PC the first time, because the app is not signed. Choose More info, then Run anyway.

To run it from this folder instead, double-click `run.bat`. The first launch installs what it needs. After that it opens straight away.

Add PDFs with **Add PDFs**, or drop them on the window. The last files reopen next time.
PDF pages scroll continuously by default. In **Settings → PDF Navigation**, choose **Single page (arrows)** to use one page at a time.

## Search

**Settings → Word distance** allows 0–100 intervening words. The first launch of v1.6 starts at 25, then Lookup remembers your choice.

Type in the bar. Results update as you type, including halfway through a word: `balanced scoreca` finds `balanced scorecard`. In the search box, ↑ ↓ move through hits: the page jumps to the words, and the right panel shows the hit plus the sentences that follow it.

**Broad** is the default. It also finds close wording, so `data mining` matches `data mine`, light typos, and words that sound similar.

**Exact** finds the words in the order you typed. Ctrl+B switches mode.

Put a word in quotes to keep it whole. `"edi"` finds EDI and not credit, media, or editor. Without quotes, `edi` also finds those, because the letters sit inside the longer word. The same works for `"ERP"`.

## Keys

- Click the PDF or a result, then use ↑ ↓ to scroll or ← → to flip pages in single-page mode.
- In the search box, ↑ ↓ move through hits.
- Ctrl+O add PDFs
- Ctrl+F search
- Ctrl+B Exact / Broad
- Ctrl+0 fit the page
- Ctrl+scroll zoom

Scanned PDFs with no text layer cannot be searched. The file chip says “no text” when that happens.
