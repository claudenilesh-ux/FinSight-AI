# Everything that talks to a language model lives in this package.
#
# Read the files in this order:
#   1. settings.py       which model to use, read from .env
#   2. providers.py      the mock and the free local Ollama model, behind one interface
#   3. prompts.py        loads the versioned prompt files in prompts/
#   4. number_check.py   checks that every number in a model's text came from Python
#   5. gateway.py        the one function every model call goes through
#   6. explanations.py   the first AI feature: explain one ratio in plain words
