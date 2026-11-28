<p align="center">
  <img src="./assets/logo.png" width="120" alt="UTGPT" />
</p>

<h1 align="center">UTGPT</h1>

<p align="center">
  An offline AI chat app for Ubuntu Touch that runs local GGUF models on your phone.
</p>

<p align="center">
  <a href="https://open-store.io/app/utgpt.surajyadav">
    <img src="https://open-store.io/badges/en_US.png" alt="OpenStore" width="180" />
  </a>
</p>

## Features

- **Fast local inference:** Keeps `llama-server` warm in memory between messages so repeated turns do not reload the model from disk, with automatic fallback to `llama-completion` or `llama-cli`.
- **Flexible model sources:** Download from the built-in catalog, browse `.gguf` files in any public Hugging Face repo, paste a direct `.gguf` URL, or import a local `.gguf` file.
- **Offline vision:** Uses Cactus Mirage (~22 MB) for on-device OCR, scene description, and object detection on attached images.
- **Optional web search:** Auto or manual DuckDuckGo, Wikipedia, weather, and math/date helpers.
- **Battery and memory controls:** Tune threads, context size, Flash Attention, and KV cache quantization, enable Battery Saver mode, or set an idle auto-unload timer.
- **Chat management:** SQLite session history, Markdown rendering, `<think>` formatting, response regeneration, and Markdown/JSON export and backup import.

## Architecture

```mermaid
flowchart TD
    UI[QML UI] <-->|PyOtherSide| Py[Python Backend]
    Py <--> DB[(SQLite History)]
    Py -->|HTTP SSE| Server[llama-server - Persistent]
    Py -.->|Fallback| CLI[llama-cli / llama-completion]
    Py --> Mirage[Cactus Mirage Vision]
    Py --> Search[Web Search & Tools]
```

## Build and Run

Requires [Clickable](https://clickable-ut.dev/).

```bash
# Run on desktop
clickable desktop

# Build and install on a connected Ubuntu Touch device
clickable

# Run unit tests
pytest -q
```

## License

MIT — see [LICENSE](./LICENSE).
