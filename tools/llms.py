"""Keep code in comparison tables runnable in the mkdocs-llmstxt export."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bs4 import BeautifulSoup


def preprocess(soup: BeautifulSoup, _output: str) -> None:
    """Keep multiline code intact when a table compares two implementations."""
    for table in soup.select("table:has(pre)"):
        labels = [heading.get_text(strip=True) for heading in table.select("thead th")]
        section = soup.new_tag("section")
        for row in table.select("tbody tr"):
            topic, *cells = row.find_all("td", recursive=False)
            topic.name = "h2"
            section.append(topic)
            for label, cell in zip(labels[1:], cells, strict=True):
                heading = soup.new_tag("h3")
                heading.string = label
                section.append(heading)
                cell.name = "div"
                section.append(cell)
        table.replace_with(section)
