# Ayra Pet for macOS

**Nine desktop companions. Seven live phosphor states. Native Apple Silicon AppKit Liquid Glass, computer use, macOS voice mode, and multi-provider AI.**

Ayra Pet is a non-activating macOS desktop companion (`NSPanel` + `NSVisualEffectView` Liquid Glass) that roams unobtrusively around your open windows, shifts smoothly between 7 live state expressions, and opens into a frosted chat & agent cloud on click.

- **Website:** [https://ayrapet.xyz/](https://ayrapet.xyz/)
- **Latest macOS Installer:** [**Download `AyraPet-v1.1.1-macOS.dmg`**](https://github.com/timurabi3/ayra-pet/releases/latest/download/AyraPet-v1.1.1-macOS.dmg)

---

## Core Capabilities

- **Desktop Control & Computer Use:** Read on-screen window accessibility trees (`screen_read`), capture screenshots (`screenshot`), click UI controls (`ui_click`), type (`ui_type`), send shortcuts (`ui_key`), open apps (`app_open`), run shell commands (`shell` / `shell_start`), edit files safely, search the web via DuckDuckGo (`web_search`), schedule background tasks, and delegate parallel read-only subtasks (`delegate`) — gated by `Auto`, `Ask`, and `Read-only` permission modes plus a first-look screen consent prompt and built-in secret/system safety denylist.
- **Native macOS Voice Mode:** On-device Speech recognition and `AVFoundation` voice replies (`en-US`, `de-DE`, `fr-FR`, `es-ES`, `tr-TR`, `ja-JP`) with instant partial-transcript app launching (`"open Safari"`, `"open Finder"`) and hands-free spoken chat.
- **Multi-Provider Streaming & Keychain Security:** Bring your own API key (stored exclusively in macOS Keychain under `ayra-pet-mac`) or run locally via Ollama:
  - **Anthropic** (Claude with streaming, tools & vision)
  - **OpenAI** (GPT with streaming, tools & vision)
  - **Google Gemini** (streaming SSE, function calling & vision)
  - **DeepSeek** (streaming, reasoning & tools)
  - **OpenRouter** (streaming, tools & vision)
  - **GLM / Z.ai** (streaming & tools)
  - **Ollama** (100% local on-device inference, zero API key required)
- **Built-in Auto-Updater (`Settings… → Updates`):** Configure automatic checks (`startup` / `daily` / `weekly`), optional silent auto-install, or trigger one-click **Check for Updates / Install** with HTTPS GitHub Release verification, SHA-256 checksum checks, and `codesign` validation before atomic app swap & relaunch.
- **Zero Telemetry / Standalone:** Pure local macOS app — no cloud account, no analytics, no hardcoded keys.

---

## 9 Companion Skins × 7 Contract States

![Ayra Pet 9 skins across 7 states (Dark)](docs/showcase-dark.png)

<details>
<summary>Light-background render verification (9 skins × 7 states)</summary>

![Ayra Pet 9 skins across 7 states (Light)](docs/showcase-light.png)

</details>

| Skin | Highlights |
|---|---|
| **Pikachu** | Default electric companion with lightning tail, paw detail, and state collar charm |
| **Cassette** | Original warm retro CRT character with phosphor expressions and classic power LED |
| **Clippy** | Expressive articulated chrome companion with arched eyebrows |
| **Kirby** | Soft rose spherical character with glossy multi-tone kawaii eyes |
| **Nyan Cat** | Floating frosted Pop-Tart sprite with continuous pastel rainbow trail |
| **Tamagotchi** | Handheld teal keychain capsule with animated pixel-matrix character screen |
| **Dalek** | Metallic bronze carapace with glowing eyestalk iris and domed sensor orbs |
| **TARDIS** | Authentic St. John Ambulance Police Box + **custom 3D "bigger on the inside" portal open & fold-back close animations** |
| **Hello Kitty** | Mirrored plush companion hugging Tiny Chum + **scoped crisp-white chat text & pink `[mic] off` pill styling** |

### Hello Kitty Scoped Chat Bubble vs Default

![Hello Kitty scoped white text and pink mic chip](docs/hellokitty-bubble.png)

---

## Install on macOS

1. Download [**`AyraPet-v1.1.1-macOS.dmg`**](https://github.com/timurabi3/ayra-pet/releases/latest/download/AyraPet-v1.1.1-macOS.dmg).
2. Open the `.dmg` and drag **Ayra Pet.app** to **Applications**.
3. First launch (ad-hoc signed indie build):
   - Right-click **Ayra Pet.app** in Applications → **Open** (or run `xattr -cr "/Applications/Ayra Pet.app"` in Terminal), then confirm **Open**.
4. Right-click the pet anywhere on screen for **`Pets ▸`**, **`Agent mode ▸`**, **`Voice mode`**, **`Model…`**, or **`Settings…`**. Left-click the pet to toggle the Liquid Glass chat cloud.

> On first launch, default settings are copied to `~/Library/Application Support/AyraPet/pet-behaviour.json`. Add any API key in **Model…** (stored in macOS Keychain) or point Ollama at a local model to start chatting right away.

---

## Build from Source

Requires macOS with Python 3.13+, PyObjC, `certifi`, and PyInstaller:

```bash
chmod +x packaging/build_dmg.sh
./packaging/build_dmg.sh
```

The standalone bundle and disk image are emitted to `dist/Ayra Pet.app` and `dist/AyraPet-v1.0.0-macOS.dmg`.

## License

MIT
