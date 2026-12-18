# Veck.io

A self-hosted copy of the official **Veck.io** Unity WebGL build, version `0.0.2482`.

- Original game: https://veck.io/
- Official build source: https://veck.io/Build/
- Streaming assets: https://veck.io/StreamingAssets/aa0.0.2482/
- Cosmetic and map bundles continue to load from the official `files.veck.io` CDN.

The deployment workflow checks the official game every six hours and whenever it runs. It downloads the official build, updates the Unity configuration, saves the synced files back to the repository, and publishes to GitHub Pages. If the official site is unavailable or changes format, it preserves the checked-in build and any existing streaming assets. Before the first deployment, enable Pages in the repository settings and select **GitHub Actions** as the build and deployment source (Settings → Pages). A manifest prompts already-open clients to reload when a new build is deployed. The ad SDK is replaced by a small no-ad compatibility shim; the game build itself is unchanged.

Veck.io and its assets are the property of Legion Platforms.

> [!WARNING]
> This mirror is not affiliated with or endorsed by them. This mirror is also not for public recreation, only use, forking of this project or stealing affiliated code is not allowed, this is for your saftey. as I do not own this game, and I cannot protect you from any lawsuits
