LIGHT LINKING TOOL — Enhanced prototype for Unreal Engine 5.5

INSTALL
1. Back up the existing folder:
   <Project>/Plugins/LightLinkingTool/
2. Close Unreal Editor and Visual Studio.
3. Replace the plugin files using this package:
   LightLinkingTool.uplugin -> Plugins/LightLinkingTool/
   Source/LightLinkingTool/LightLinkingTool.Build.cs -> Source/LightLinkingTool/
   Source/LightLinkingTool/Public/*.h -> Source/LightLinkingTool/Public/
   Source/LightLinkingTool/Private/*.cpp -> Source/LightLinkingTool/Private/
4. Generate Visual Studio project files if needed.
5. Open the solution and build TTBPOST Development Editor | Win64.
6. Start Unreal and use Tools > Light Linking Tool.

FEATURES
- Lists renderable actors/components in the currently open editor world (not just Asset Registry assets).
- Basic category classification using actor/class names.
- Search and category filtering.
- Lists all ALight actors; multi-select lights.
- Select one target actor, choose Lighting Channel 1 or 2, and apply a profile to selected lights.
- Save/load shot-specific JSON profiles under Saved/LightLinking.
- Editor transactions for link/unlink operations and Select Actor helper.

IMPORTANT LIMITATION
Unreal Lighting Channels are shared global channels, not independent Maya-style per-light/per-object links.
Only two custom channels are available. Actors sharing a channel receive light from lights assigned to that channel.
The plugin displays a confirmation warning before applying a profile. Test on a duplicate shot and verify rendering before production use.
The current implementation is a prototype and has not been compiled/tested against your local project in this environment.
It does not auto-save the level. After reviewing the result, save the level manually.
