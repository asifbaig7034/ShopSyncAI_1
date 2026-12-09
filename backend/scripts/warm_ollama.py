"""Legacy command name: validate the shared Groq configuration without inference."""
from time import monotonic
from backend.app.infrastructure.integrations.llm import get_llm


class WarmupError(RuntimeError):pass


def warm_model(settings=None):
    start=monotonic()
    try:get_llm(settings)
    except ValueError as error:raise WarmupError(str(error)) from None
    return monotonic()-start


def main():
    warm_model()
    print('Groq configuration is ready; no model warm-up API call was made.')
    return 0

if __name__=='__main__':raise SystemExit(main())
