using UnrealBuildTool;

public class LightLinkingTool : ModuleRules
{
    public LightLinkingTool(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

        PublicDependencyModuleNames.AddRange(new string[]
        {
            "Core",
            "CoreUObject",
            "Engine"
        });

        PrivateDependencyModuleNames.AddRange(new string[]
        {
            "UnrealEd",
            "LevelEditor",
            "Slate",
            "SlateCore",
            "InputCore",
            "ToolMenus",
            "Projects",
            "Json",
            "JsonUtilities"
        });
    }
}