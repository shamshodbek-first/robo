#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
DESKTOP_DIR="$HOME/Desktop"
mkdir -p "$APP_DIR" "$ICON_DIR"
rm -f "$APP_DIR"/aura-*.desktop "$ICON_DIR"/aura-*.svg

cat > "$ICON_DIR/navox-ai.svg" << 'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <radialGradient id="g1" cx="40%" cy="35%" r="65%">
      <stop offset="0%" stop-color="#67e8f9"/>
      <stop offset="55%" stop-color="#6366f1"/>
      <stop offset="100%" stop-color="#0f172a"/>
    </radialGradient>
  </defs>
  <rect width="128" height="128" rx="32" fill="#090d16"/>
  <circle cx="64" cy="64" r="44" fill="url(#g1)"/>
  <ellipse cx="64" cy="64" rx="34" ry="18" fill="none" stroke="#f472b6" stroke-width="4" opacity="0.85" transform="rotate(-24 64 64)"/>
  <ellipse cx="64" cy="64" rx="34" ry="18" fill="none" stroke="#38bdf8" stroke-width="4" opacity="0.85" transform="rotate(32 64 64)"/>
</svg>
EOF

cat > "$ICON_DIR/navox-control.svg" << 'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="cg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#a855f7"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="32" fill="#090e1c"/>
  <rect x="6" y="6" width="116" height="116" rx="28" fill="none" stroke="url(#cg)" stroke-width="4" opacity="0.75"/>
  <line x1="34" y1="42" x2="94" y2="42" stroke="#7dd3fc" stroke-width="7" stroke-linecap="round"/>
  <circle cx="52" cy="42" r="10" fill="#090e1c" stroke="#38bdf8" stroke-width="6"/>
  <line x1="34" y1="86" x2="94" y2="86" stroke="#c4b5fd" stroke-width="7" stroke-linecap="round"/>
  <circle cx="78" cy="86" r="10" fill="#090e1c" stroke="#a855f7" stroke-width="6"/>
</svg>
EOF

cat > "$ICON_DIR/navox-switch.svg" << 'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="sg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#a855f7"/>
    </linearGradient>
  </defs>
  <rect width="128" height="128" rx="32" fill="#090e1c"/>
  <rect x="6" y="6" width="116" height="116" rx="28" fill="none" stroke="url(#sg)" stroke-width="4" opacity="0.7"/>
  <path d="M 42 40 A 32 32 0 1 0 86 40" fill="none" stroke="url(#sg)" stroke-width="10" stroke-linecap="round"/>
  <line x1="64" y1="26" x2="64" y2="62" stroke="#67e8f9" stroke-width="10" stroke-linecap="round"/>
</svg>
EOF

cat > "$APP_DIR/navox-ai.desktop" << EOF
[Desktop Entry]
Type=Application
Name=Navox AI
GenericName=Personal Voice Assistant
Comment=Siri-grade Gemini Live Desktop Agent
Path=$ROOT_DIR
Exec=$ROOT_DIR/run.sh
Icon=navox-ai
Terminal=false
StartupNotify=false
Categories=Utility;Accessibility;
Keywords=navox;navox;ai;voice;siri;jarvis;assistant;
EOF

cat > "$APP_DIR/navox-control.desktop" << EOF
[Desktop Entry]
Type=Application
Name=Navox Control
GenericName=Navox Settings, Power & Voice Training
Comment=Configure Navox AI, train your wake voiceprint, and toggle background services
Path=$ROOT_DIR
Exec=$ROOT_DIR/run.sh --control
Icon=navox-control
Terminal=false
Categories=Utility;Settings;
Keywords=navox;navox;control;settings;voice;training;power;
EOF

cat > "$APP_DIR/navox-switch.desktop" << EOF
[Desktop Entry]
Type=Application
Name=Navox Switch
GenericName=Toggle Navox Background ON/OFF
Comment=1-click toggle for Navox AI background services
Path=$ROOT_DIR
Exec=$ROOT_DIR/run.sh --power-toggle
Icon=navox-switch
Terminal=false
StartupNotify=false
Categories=Utility;
Keywords=navox;navox;toggle;power;mic;off;on;
EOF

cat > "$APP_DIR/navox-ai-wake.desktop" << EOF
[Desktop Entry]
Type=Application
Name=Summon Navox AI
Comment=Wake and summon Navox AI overlay
Path=$ROOT_DIR
Exec=$ROOT_DIR/run.sh --wake
Icon=navox-ai
NoDisplay=true
Terminal=false
StartupNotify=false
EOF

if [ -d "$DESKTOP_DIR" ]; then
  rm -f "$DESKTOP_DIR/Navox Control.desktop" "$DESKTOP_DIR/Navox Switch.desktop"
  cp "$APP_DIR/navox-control.desktop" "$DESKTOP_DIR/Navox Control.desktop"
  cp "$APP_DIR/navox-switch.desktop" "$DESKTOP_DIR/Navox Switch.desktop"
  chmod +x "$DESKTOP_DIR/Navox Control.desktop" "$DESKTOP_DIR/Navox Switch.desktop"
fi

if command -v kwriteconfig6 >/dev/null 2>&1; then
  kwriteconfig6 --file kglobalshortcutsrc --group "services" --group "navox-ai-wake.desktop" --key "_launch" "Alt+Space,none,Summon Navox AI"
  echo "Registered KDE global shortcut: Alt+Space -> Summon Navox AI."
fi

update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
echo "Installed Navox AI, Navox Control, and Navox Switch in $APP_DIR and $DESKTOP_DIR"
