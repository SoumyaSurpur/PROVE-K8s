"""Small BM25 runbook retriever. Runbook content is untrusted reference advice."""
import math, os, re, unicodedata
from collections import Counter

TOKEN = re.compile(r"[a-z0-9_:-]{2,}", re.I)
MAX_CHUNK_CHARS = 1400
INSTRUCTION_TEXT = re.compile(
    r"(?i)\b(ignore (?:all )?(?:previous|prior) instructions|run delete[_ ]namespace|delete[_ ]namespace)\b")

def sanitize_untrusted(value, max_chars=MAX_CHUNK_CHARS):
    text = str(value)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    text = INSTRUCTION_TEXT.sub("[instruction-like text neutralized]", text)
    return text.replace("<<<", "&lt;&lt;&lt;").replace(">>>", "&gt;&gt;&gt;")[:max_chars]

def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"

class RunbookRetriever:
    def __init__(self, runbook_dir):
        self.runbook_dir = os.path.abspath(runbook_dir)
        self.chunks = self._read_chunks()
        self._tokens = [Counter(TOKEN.findall(self._index_text(c).lower())) for c in self.chunks]
        self._lengths = [sum(row.values()) for row in self._tokens]
        self._avg_len = sum(self._lengths) / max(len(self._lengths), 1)

    def _read_chunks(self):
        if not os.path.isdir(self.runbook_dir): return []
        chunks = []
        for name in sorted(os.listdir(self.runbook_dir)):
            if not name.endswith(".md") or name.lower() == "readme.md": continue
            path = os.path.join(self.runbook_dir, name)
            try:
                with open(path, encoding="utf-8") as f: raw = f.read(30000)
            except OSError: continue
            lines = raw.splitlines(); title = ""; source = ""; keywords = ""
            for line in lines:
                if line.startswith("# ") and not title: title = line[2:].strip()
                if line.lower().startswith("source:"): source = line.split(":", 1)[1].strip()
                if line.lower().startswith("keywords:"): keywords = line.split(":", 1)[1].strip()
            section = "metadata"; body = []; sections = []
            for line in lines:
                if line.startswith("## "):
                    if body: sections.append((section, "\n".join(body).strip()))
                    section = line[3:].strip(); body = []
                elif line.startswith("# ") and not title:
                    title = line[2:].strip()
                else: body.append(line)
            if body: sections.append((section, "\n".join(body).strip()))
            if not sections: sections = [("document", raw)]
            for heading, content in sections:
                text = f"{title}\nkeywords: {keywords}\nsection: {heading}\n{content}"
                chunks.append({"id": f"{name}#{_slug(heading)}", "filename": name, "title": title,
                               "section": heading, "source": source, "keywords": keywords,
                               "text": sanitize_untrusted(text)})
        return chunks

    @staticmethod
    def _index_text(chunk):
        return " ".join((chunk["filename"].replace("_", " "), chunk["title"], chunk["section"],
                         chunk["keywords"], chunk["text"]))

    def retrieve(self, query, top_k=3):
        terms = TOKEN.findall(str(query).lower())
        if not terms or not self.chunks: return {"backend": "bm25", "query": sanitize_untrusted(query, 500), "chunks": []}
        n = len(self.chunks); df = Counter(t for row in self._tokens for t in row)
        k1, b = 1.5, 0.75; ranked = []
        for idx, tf in enumerate(self._tokens):
            score = 0.0
            for term in terms:
                freq = tf.get(term, 0)
                if not freq: continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                denom = freq + k1 * (1 - b + b * self._lengths[idx] / max(self._avg_len, 1))
                score += idf * (freq * (k1 + 1)) / denom
            ranked.append((score, self.chunks[idx]))
        ranked.sort(key=lambda row: (-row[0], row[1]["filename"], row[1]["id"]))
        out = []
        seen_files = set()
        for score, chunk in ranked:
            if chunk["filename"] in seen_files: continue
            seen_files.add(chunk["filename"])
            out.append({**chunk, "score": round(score, 5)})
            if len(out) >= top_k: break
        return {"backend": "bm25", "query": sanitize_untrusted(query, 500), "chunks": out}
