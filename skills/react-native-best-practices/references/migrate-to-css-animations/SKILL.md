---
name: migrate-to-css-animations
description: "Migrates React Native Reanimated shared value animations (useAnimatedStyle, useSharedValue, withTiming, withRepeat, withSequence, withDelay) to CSS transitions and animations, applying only conversions that keep behavior identical and explaining why the rest stay on shared values. Use when asked to migrate, convert, port or audit Reanimated animation code for CSS, or to simplify, modernize or drop worklets from animations. Requires Reanimated 4.x; reads the installed version and emits only what that version supports."
---

# Migrate shared value animations to CSS

The full migration skill ships inside the `react-native-reanimated` package, so it always matches the installed version. This skill only routes to it.

1. Read `node_modules/react-native-reanimated/skills/migrate-to-css-animations/SKILL.md` whole and follow it. In a workspace, `react-native-reanimated` may be hoisted to the `node_modules` of a parent folder.
2. If `react-native-reanimated` is installed but that file is missing, the installed release predates the bundled skill. Then the `.d.ts` files in `node_modules/react-native-reanimated/lib/typescript` are the exact API, and the docs cover the rest: https://docs.swmansion.com/react-native-reanimated/
