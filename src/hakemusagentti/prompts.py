"""Prompts live in config/prompts/<name>.md, versioned in the file name (channel_v1.md).

Keeping them out of the code means you can read and edit them like any text,
and the version of every prompt used can be stored with its results.
"""

from pathlib import Path
from string import Template


def load_prompt(prompts_dir: Path, prompt_name: str, /, **values: str) -> str:
    """Read a prompt file and fill in its $placeholders (a literal dollar sign is $$).

    The "/" makes the first two parameters positional-only, so that a placeholder
    may have any name, even "prompt_name".
    """
    text = (prompts_dir / f"{prompt_name}.md").read_text(encoding="utf-8")
    return Template(text).substitute(values)
