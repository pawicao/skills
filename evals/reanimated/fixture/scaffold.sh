#!/usr/bin/env bash
set -euo pipefail

FIXTURE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLED_PACKAGES=(react-native-reanimated react-native-worklets)
SKILL_PACKAGE=react-native-reanimated
SYNC_AGENT_DIRS=(.claude/skills)

main() {
  local package_variant="$1"
  cp -R "$FIXTURE_DIR/app/." .
  cp "$FIXTURE_DIR/packages/$package_variant.json" package.json
  local name
  for name in "${INSTALLED_PACKAGES[@]}"; do
    install_pinned_package "$name"
  done
  ship_skills_in_package
  replay_skills_sync
}

install_pinned_package() {
  local name="$1"
  local version
  version="$(pinned_version "$name")"
  if [[ -z "$version" ]]; then
    return
  fi
  local tarball
  tarball="$(npm pack --silent --pack-destination "$TMPDIR" "$name@$version")"
  mkdir -p "node_modules/$name"
  tar -xzf "$TMPDIR/$tarball" -C "node_modules/$name" --strip-components=1
}

ship_skills_in_package() {
  cp -R "$FIXTURE_DIR/package-skills/." "node_modules/$SKILL_PACKAGE/"
}

# Gives the app the links and the lock file that `npx skills@1.10.0 sync -a claude-code codex -y` made.
replay_skills_sync() {
  mkdir -p .agents/skills
  local skill
  for skill in "$FIXTURE_DIR"/package-skills/skills/*/; do
    skill="$(basename "$skill")"
    ln -s "../../node_modules/$SKILL_PACKAGE/skills/$skill" ".agents/skills/$skill"
    local agent_dir
    for agent_dir in "${SYNC_AGENT_DIRS[@]}"; do
      mkdir -p "$agent_dir"
      ln -s "../../.agents/skills/$skill" "$agent_dir/$skill"
    done
  done
  write_skills_lock
}

write_skills_lock() {
  local installed_version
  installed_version="$(node -p "require('./node_modules/$SKILL_PACKAGE/package.json').version")"
  node -e '
    const [lockFile, version] = process.argv.slice(1);
    const lock = JSON.parse(require("fs").readFileSync(lockFile, "utf8"));
    for (const entry of Object.values(lock.skills)) entry.version = version;
    process.stdout.write(JSON.stringify(lock, null, 2) + "\n");
  ' "$FIXTURE_DIR/skills-lock.json" "$installed_version" > skills-lock.json
}

pinned_version() {
  node -p "require('./package.json').dependencies['$1'] ?? ''"
}

main "$@"
