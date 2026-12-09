"""Token accounting: provider-reported usage (primary) + tiktoken count (cross-check)."""
from contextlib import contextmanager
from dataclasses import dataclass

try:
    import tiktoken
    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:  # tiktoken missing or no cached vocab
    _ENC = None

try:
    from langchain_core.callbacks import get_usage_metadata_callback
    HAS_USAGE_CALLBACK = True
except ImportError:
    HAS_USAGE_CALLBACK = False


def count_tokens(text: str) -> int:
    """Approximate (cl100k). Used for sizing contexts and sanity checks only."""
    if not text:
        return 0
    return len(_ENC.encode(text)) if _ENC else max(1, len(text) // 4)


@dataclass
class Usage:
    prompt: int = 0
    completion: int = 0

    @property
    def total(self) -> int:
        return self.prompt + self.completion


@contextmanager
def track_usage():
    """Sums provider-reported tokens over EVERY LLM call made inside the block,
    including calls hidden inside extract_knowledge()."""
    usage = Usage()
    with get_usage_metadata_callback() as cb:
        yield usage
    for meta in cb.usage_metadata.values():
        usage.prompt += meta.get("input_tokens", 0)
        usage.completion += meta.get("output_tokens", 0)