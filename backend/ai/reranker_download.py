# Downloads the reranker model once (spec 06b, R4). Run it from backend/:
#
#     python -m ai.reranker_download
#
# It needs the network (Hugging Face) and about 80 MB of disk. The model goes into
# RERANKER_CACHE_FOLDER (default <repo>/.cache/reranker). After that the reranker runs
# on this computer only: searches never download anything (local_files_only).
# Never run by tests, CI or the evals.

from ai.providers import download_reranker_model
from ai.settings import read_settings


def main() -> None:
    settings = read_settings()
    model = settings.reranker_model
    folder = settings.reranker_cache_folder
    print(f"Downloading the reranker model {model} into {folder} ...")
    download_reranker_model(model, folder)
    print(f"Done. The reranker model {model} is in {folder}.")
    print("To use it, set RERANKER=cross_encoder in .env (in Docker: DOCKER_RERANKER).")


if __name__ == "__main__":
    main()
