# Sourced by ./whosaid and ./bootstrap.sh, needs REPO_DIR: sets MLX_ENV, the `uv run` flags of the
# MLX speech-to-text environment.
#
# mlx-whisper lists torch as a dependency but loads it only to convert models, which whosaid never
# does. The requirements in lib/transcribe_mlx.py's header leave torch out (about 500 MB). They have
# to be the only source of mlx-whisper: an extra `--with mlx-whisper` brings torch back.
MLX_ENV=(--with-requirements "$REPO_DIR/lib/transcribe_mlx.py")
# The plain form, torch included, where that can't work: uv before 0.9 may not read requirements
# from a script, and uv splits the path at a comma.
mlx_env_why=""
if [[ "$(uv --version 2>/dev/null)" =~ ^uv\ 0\.[0-8]\. ]]; then mlx_env_why="this uv is older than 0.9"; fi
if [[ "$REPO_DIR" == *,* ]]; then mlx_env_why="the path of this checkout has a comma"; fi
if [[ -n "$mlx_env_why" ]]; then
  MLX_ENV=(--with mlx-whisper==0.4.3)
  echo "whosaid: $mlx_env_why, so the speech-to-text environment also installs torch (about 500 MB)" >&2
fi
