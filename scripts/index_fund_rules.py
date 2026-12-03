# /// script
# dependencies = ["pageindex @ git+https://github.com/VectifyAI/PageIndex.git@01e1ef370cc7441ae6a4ee7fdc22b672a0005dd6", "pypdf"]
# ///
"""Rebuild the local page-cited reference using uv run scripts/index_fund_rules.py."""
import asyncio
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from pageindex.page_index_md import md_to_tree
from pypdf import PdfReader

root = Path(__file__).resolve().parents[1]
source = root / "seed/fund_rules.pdf"
pages = []
with TemporaryDirectory() as directory:
    for number, page in enumerate(PdfReader(source).pages, 1):
        path = Path(directory) / f"page-{number}.md"
        lines = page.extract_text().splitlines()
        markdown = [("# " + line if i == 0 or re.match(r"^\d+\.\s", line) else line)
                    for i, line in enumerate(lines)]
        path.write_text("\n".join(markdown), encoding="utf-8")
        tree = asyncio.run(md_to_tree(str(path), if_add_node_text="yes"))
        assert tree["structure"], f"No headings on page {number}"
        pages.append({"page": number, "sections": tree["structure"]})
(root / "seed/fund_rules.index.json").write_text(json.dumps({
    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "pages": pages
}, indent=2), encoding="utf-8")
