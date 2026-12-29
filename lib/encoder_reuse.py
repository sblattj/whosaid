"""Word times from the encoder output Whisper already has.

Stock mlx-whisper runs its audio encoder twice per 30 s window when word times are on:
once to decode the text, and again, on the same input, to line the words up with the sound.
install() keeps the output of the first pass and hands it to the second step. The numbers are
the same ones, so the text and the word times are too.

This leans on how four mlx-whisper files work together, so it is tied to their exact content
(CHECKED). With any other content nothing is changed: transcription runs the stock way, slower,
and says so on stderr. When the mlx-whisper pin moves, test/encoder_reuse_test.py says what to do.
"""
import hashlib
import sys
import threading
from pathlib import Path

FILES = ("decoding.py", "timing.py", "transcribe.py", "whisper.py")
CHECKED = {  # sha256 of FILES joined -> the release they came from
    "fe08d0b290955d2772471f2b38fa46be6b24783c93dc58a4578a3dac51c09274": "0.4.3",
}


def fingerprint(package_dir) -> str:
    return hashlib.sha256(b"".join((Path(package_dir) / f).read_bytes() for f in FILES)).hexdigest()


def install() -> bool:
    """Patch the imported mlx-whisper; False (and a warning) when it is not a checked one."""
    import mlx_whisper

    try:
        known = fingerprint(Path(mlx_whisper.__file__).parent) in CHECKED
    except OSError:
        known = False
    if not known:
        print("whosaid: WARNING this mlx-whisper is not one whosaid was checked with "
              f"({', '.join(CHECKED.values())}), so word times take a second encoder pass per window: "
              "slower, same transcript.", file=sys.stderr, flush=True)
        return False

    from mlx_whisper import timing
    from mlx_whisper.whisper import Whisper
    if getattr(timing.find_alignment, "reuses_encoder", False):
        return True
    stock_decode, stock_align, stock_forward = Whisper.decode, timing.find_alignment, Whisper.forward_with_cross_qk
    last = threading.local()  # .mel: the last window decoded, .features: its encoder output

    def decode(self, mel, *args, **kwargs):
        result = stock_decode(self, mel, *args, **kwargs)
        last.mel, last.features = (mel, result.audio_features) if mel.ndim == 2 else (None, None)
        return result

    def find_alignment(model, tokenizer, text_tokens, mel, *args, **kwargs):
        # the very same array object, so never another window's output
        if mel is getattr(last, "mel", None):
            mel = last.features
        last.mel = last.features = None
        return stock_align(model, tokenizer, text_tokens, mel, *args, **kwargs)

    def forward_with_cross_qk(self, mel, tokens):
        # encoder output in place of a mel, told apart by shape as mlx-whisper's own decode() does
        if mel.shape[-2:] == (self.dims.n_audio_ctx, self.dims.n_audio_state):
            logits, _, cross_qk = self.decoder(tokens, mel)
            return logits, cross_qk
        return stock_forward(self, mel, tokens)

    find_alignment.reuses_encoder = True
    Whisper.decode, Whisper.forward_with_cross_qk = decode, forward_with_cross_qk
    timing.find_alignment = find_alignment
    return True
