"""Extract embedded dashboard screenshots from S0_PROVE_K8s.pptx into docs/screenshots/.

Usage:
    python scripts/extract_pptx_assets.py path/to/S0_PROVE_K8s.pptx
"""
import os
import sys
import zipfile


SLIDE_TO_NAME = {
    12: "01_healthy_baseline",
    13: "02_memleak_recovery",
    14: "03_abrupt_badrelease_rollback",
    15: "04_traffic_surge_warning",
    16: "05_traffic_surge_recovery",
    17: "06_gradual_release_warning",
    18: "07_gradual_release_rollback",
    19: "08_cpuhog_escalation",
}


def extract(pptx_path: str, out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    with zipfile.ZipFile(pptx_path, "r") as zf:
        media = sorted(
            n for n in zf.namelist()
            if n.startswith("ppt/media/") and n.lower().endswith((".png", ".jpg", ".jpeg"))
        )
        # Map slide XML rels to media files when available
        extracted = 0
        for slide_num, slug in SLIDE_TO_NAME.items():
            rels_name = f"ppt/slides/_rels/slide{slide_num}.xml.rels"
            if rels_name not in zf.namelist():
                continue
            rels_xml = zf.read(rels_name).decode("utf-8", errors="ignore")
            candidates = []
            for token in rels_xml.split('Target="')[1:]:
                target = token.split('"', 1)[0]
                if "/media/" in target or target.startswith("../media/"):
                    norm = "ppt/" + target.replace("../", "")
                    if norm in media:
                        info = zf.getinfo(norm)
                        candidates.append((info.file_size, norm))
            if not candidates:
                continue
            # Largest non-header image on the slide is the dashboard screenshot
            candidates.sort(reverse=True)
            _, chosen = candidates[0]
            ext = os.path.splitext(chosen)[1].lower()
            dest = os.path.join(out_dir, f"{slug}{ext}")
            with open(dest, "wb") as f:
                f.write(zf.read(chosen))
            extracted += 1
            print(f"Extracted slide {slide_num} -> {dest}")
    print(f"Done. Extracted {extracted} screenshot(s) to {out_dir}.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/extract_pptx_assets.py <path-to-S0_PROVE_K8s.pptx>")
    extract(sys.argv[1], os.path.join(os.path.dirname(__file__), "..", "docs", "screenshots"))
