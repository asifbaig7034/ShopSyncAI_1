"""Read-only health checks for the local application services (no credentials)."""
import json
from urllib.request import ProxyHandler, build_opener


def main():
    opener = build_opener(ProxyHandler({}))
    for name, url in (
        ("Backend", "http://127.0.0.1:8000/api/health"),
        ("Frontend", "http://127.0.0.1:5173/owner"),
        ("Local email inbox", "http://127.0.0.1:8025/api/v1/info"),
        ("Local AI", "http://127.0.0.1:11434/api/tags"),
    ):
        try:
            with opener.open(url, timeout=5) as response:
                if name == "Local AI":
                    models = json.load(response).get("models", [])
                    print(name + ": " + (", ".join(m["name"] for m in models) or "server ready; model download pending"))
                else:
                    print(f"{name}: HTTP {response.status}")
        except Exception as error:
            print(f"{name}: {type(error).__name__}")


if __name__ == "__main__":
    main()
