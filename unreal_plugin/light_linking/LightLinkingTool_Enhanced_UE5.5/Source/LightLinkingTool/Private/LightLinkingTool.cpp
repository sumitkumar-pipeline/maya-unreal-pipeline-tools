#include "LightLinkingTool.h"
#include "SLightLinkingPanel.h"

#include "ToolMenus.h"
#include "Framework/Application/SlateApplication.h"
#include "Widgets/SWindow.h"
#include "Widgets/Docking/SDockTab.h"
#include "Framework/Docking/TabManager.h"

#define LOCTEXT_NAMESPACE "LightLinkingTool"

static const FName LightLinkingTabName(TEXT("LightLinkingToolPanel"));

void FLightLinkingToolModule::StartupModule()
{
    UToolMenus::RegisterStartupCallback(
        FSimpleMulticastDelegate::FDelegate::CreateRaw(this, &FLightLinkingToolModule::RegisterMenus));
}

void FLightLinkingToolModule::ShutdownModule()
{
    UToolMenus::UnRegisterStartupCallback(this);
    UToolMenus::UnregisterOwner(this);
}

void FLightLinkingToolModule::RegisterMenus()
{
    FToolMenuOwnerScoped OwnerScoped(this);
    UToolMenu* Menu = UToolMenus::Get()->ExtendMenu("LevelEditor.MainMenu.Tools");
    FToolMenuSection& Section = Menu->FindOrAddSection("LightLinkingTool");
    Section.AddMenuEntry(
        "OpenLightLinkingTool",
        LOCTEXT("OpenLightLinkingToolLabel", "Light Linking Tool"),
        LOCTEXT("OpenLightLinkingToolTooltip", "Open the shot actor and light linking panel."),
        FSlateIcon(),
        FUIAction(FExecuteAction::CreateRaw(this, &FLightLinkingToolModule::OpenLightLinkingPanel)));
}

void FLightLinkingToolModule::OpenLightLinkingPanel()
{
    if (!FSlateApplication::IsInitialized())
    {
        return;
    }

    TSharedRef<SWindow> Window = SNew(SWindow)
        .Title(LOCTEXT("LightLinkingWindowTitle", "Shot Light Linking Tool"))
        .ClientSize(FVector2D(980.0f, 760.0f))
        .SupportsMinimize(true)
        .SupportsMaximize(true)
        [
            SNew(SLightLinkingPanel)
        ];

    FSlateApplication::Get().AddWindow(Window);
}

IMPLEMENT_MODULE(FLightLinkingToolModule, LightLinkingTool)

#undef LOCTEXT_NAMESPACE