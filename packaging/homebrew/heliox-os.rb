# Template. scripts/fill_package_manifests.py writes the real cask for a release (see packaging/README.md).
# Homebrew disables casks whose app fails Gatekeeper, so this cask is for a notarised build only.
cask "heliox-os" do
  arch arm: "aarch64", intel: "x64"

  version "@VERSION@"
  sha256 arm:   "@SHA256_MACOS_ARM@",
         intel: "@SHA256_MACOS_INTEL@"

  url "https://github.com/VyomKulshrestha/Heliox-OS/releases/download/v#{version}/Heliox-OS_#{version}_#{arch}.dmg",
      verified: "github.com/VyomKulshrestha/Heliox-OS/"
  name "Heliox OS"
  desc "Desktop agent that shows its plan, asks before risky steps and can undo"
  homepage "https://www.helioxos.dev/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on macos: ">= :catalina"

  app "Heliox-OS.app"

  # Heliox's own folders, as docs/FIRST_RUN.md ("Removing Heliox's files") lists them. Only `brew uninstall --zap`
  # removes them; they hold the person's settings and data as well as the environment first run creates.
  zap trash: [
    "~/.cache/heliox",
    "~/.config/heliox-os",
    "~/.heliox",
    "~/.local/share/heliox-os",
    "~/.local/state/heliox-os",
    "~/Library/Application Support/com.helioxos.app",
    "~/Library/Caches/com.helioxos.app",
    "~/Library/Caches/heliox-os",
    "~/Library/WebKit/com.helioxos.app",
  ]
end
