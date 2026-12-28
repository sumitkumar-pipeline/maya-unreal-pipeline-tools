#include "SLightLinkingPanel.h"

#include "Editor.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "Engine/Light.h"
#include "Components/PrimitiveComponent.h"
#include "Components/LightComponent.h"
#include "Misc/MessageDialog.h"
#include "Misc/Paths.h"
#include "HAL/FileManager.h"
#include "Misc/FileHelper.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"
#include "Serialization/JsonReader.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Layout/SScrollBox.h"
#include "Widgets/Layout/SSeparator.h"
#include "Widgets/Text/STextBlock.h"
#include "Widgets/Input/SButton.h"
#include "Widgets/Input/SEditableTextBox.h"
#include "Widgets/Input/SSearchBox.h"
#include "Widgets/Input/SComboBox.h"
#include "Widgets/Views/STableRow.h"
#include "Styling/AppStyle.h"
#include "ScopedTransaction.h"
#include "UObject/UnrealType.h"

#define LOCTEXT_NAMESPACE "SLightLinkingPanel"

namespace
{
    UWorld* GetCurrentEditorWorld()
    {
        return GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
    }

    FString CleanShotName(const FString& InName)
    {
        FString Out = InName;
        for (TCHAR& C : Out)
        {
            if (!(FChar::IsAlnum(C) || C == TEXT('_') || C == TEXT('-')))
            {
                C = TEXT('_');
            }
        }
        return Out;
    }

    void SetComponentChannels(UActorComponent* Component, bool bChannel0, bool bChannel1, bool bChannel2)
    {
        if (!Component) return;

        // LightingChannels is an editor-exposed FLightingChannels property on primitive and light components.
        FStructProperty* ChannelsProperty = FindFProperty<FStructProperty>(Component->GetClass(), TEXT("LightingChannels"));
        if (!ChannelsProperty || !ChannelsProperty->Struct) return;

        void* ChannelsMemory = ChannelsProperty->ContainerPtrToValuePtr<void>(Component);
        FBoolProperty* Channel0Property = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel0"));
        FBoolProperty* Channel1Property = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel1"));
        FBoolProperty* Channel2Property = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel2"));

        if (Channel0Property) Channel0Property->SetPropertyValue(ChannelsMemory, bChannel0);
        if (Channel1Property) Channel1Property->SetPropertyValue(ChannelsMemory, bChannel1);
        if (Channel2Property) Channel2Property->SetPropertyValue(ChannelsMemory, bChannel2);

        Component->Modify();
        Component->MarkRenderStateDirty();
    }

    void GetCurrentChannels(UActorComponent* Component, bool& bChannel0, bool& bChannel1, bool& bChannel2)
    {
        bChannel0 = true;
        bChannel1 = false;
        bChannel2 = false;
        if (!Component) return;

        FStructProperty* ChannelsProperty = FindFProperty<FStructProperty>(Component->GetClass(), TEXT("LightingChannels"));
        if (!ChannelsProperty || !ChannelsProperty->Struct) return;

        void* ChannelsMemory = ChannelsProperty->ContainerPtrToValuePtr<void>(Component);
        if (FBoolProperty* P = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel0")))
            bChannel0 = P->GetPropertyValue(ChannelsMemory);
        if (FBoolProperty* P = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel1")))
            bChannel1 = P->GetPropertyValue(ChannelsMemory);
        if (FBoolProperty* P = FindFProperty<FBoolProperty>(ChannelsProperty->Struct, TEXT("bChannel2")))
            bChannel2 = P->GetPropertyValue(ChannelsMemory);
    }

    void SetActorChannel(AActor* Actor, int32 Channel)
    {
        if (!Actor) return;
        Actor->Modify();
        TArray<UPrimitiveComponent*> Components;
        Actor->GetComponents<UPrimitiveComponent>(Components);
        for (UPrimitiveComponent* Component : Components)
        {
            if (!Component) continue;
            if (Channel == 1) SetComponentChannels(Component, false, true, false);
            else SetComponentChannels(Component, false, false, true);
        }
    }

    void SetLightChannel(AActor* Actor, int32 Channel, bool bEnable)
    {
        if (!Actor) return;
        Actor->Modify();
        TArray<ULightComponent*> Components;
        Actor->GetComponents<ULightComponent>(Components);
        for (ULightComponent* Component : Components)
        {
            if (!Component) continue;
            bool b0, b1, b2;
            GetCurrentChannels(Component, b0, b1, b2);
            // This profile makes the selected light use only the selected custom channel.
            // This is deliberately explicit because Lighting Channels are shared globally.
            if (bEnable)
            {
                SetComponentChannels(Component, false, Channel == 1, Channel == 2);
            }
            else
            {
                SetComponentChannels(Component, true, false, false);
            }
        }
    }
}

void SLightLinkingPanel::Construct(const FArguments& InArgs)
{
    SelectedCategory = TEXT("All");
    CategoryOptions = {
        MakeShared<FString>(TEXT("All")),
        MakeShared<FString>(TEXT("Character / Cache")),
        MakeShared<FString>(TEXT("Set / Environment")),
        MakeShared<FString>(TEXT("Prop")),
        MakeShared<FString>(TEXT("Other"))
    };
    ChannelOptions = {
        MakeShared<FString>(TEXT("Lighting Channel 1")),
        MakeShared<FString>(TEXT("Lighting Channel 2"))
    };

    ChildSlot
    [
        SNew(SBorder)
        .Padding(10)
        [
            SNew(SVerticalBox)

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(STextBlock)
                .Text(LOCTEXT("Title", "SHOT LIGHT LINKER"))
                .Font(FAppStyle::GetFontStyle("HeadingExtraSmall"))
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(STextBlock)
                .AutoWrapText(true)
                .Text(LOCTEXT("Intro", "Browse actors in the open shot, select a target actor, select one or more lights, then apply a Lighting Channel profile. This uses shared Unreal Lighting Channels, not independent Maya-style links."))
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().Padding(0, 0, 8, 0)
                [
                    SNew(SButton)
                    .Text(LOCTEXT("Refresh", "Refresh Shot Actors + Lights"))
                    .OnClicked(this, &SLightLinkingPanel::OnRefreshClicked)
                ]
                + SHorizontalBox::Slot().FillWidth(1)
                [
                    SNew(STextBlock)
                    .Text(LOCTEXT("RefreshHelp", "Refresh after changing the open shot level."))
                ]
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 6)
            [
                SNew(STextBlock)
                .Text(LOCTEXT("ActorHeading", "SHOT ACTORS"))
                .Font(FAppStyle::GetFontStyle("Bold"))
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 4)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().FillWidth(0.65f).Padding(0, 0, 6, 0)
                [
                    SAssignNew(SearchBox, SSearchBox)
                    .HintText(LOCTEXT("SearchHint", "Search actors by name or class..."))
                    .OnTextChanged(this, &SLightLinkingPanel::OnSearchChanged)
                ]
                + SHorizontalBox::Slot().FillWidth(0.35f)
                [
                    SAssignNew(CategoryCombo, SComboBox<TSharedPtr<FString>>)
                    .OptionsSource(&CategoryOptions)
                    .InitiallySelectedItem(CategoryOptions[0])
                    .OnGenerateWidget_Lambda([](TSharedPtr<FString> Item)
                    {
                        return SNew(STextBlock).Text(FText::FromString(Item.IsValid() ? *Item : TEXT("All")));
                    })
                    .OnSelectionChanged(this, &SLightLinkingPanel::OnCategoryChanged)
                    [
                        SNew(STextBlock).Text_Lambda([this]()
                        {
                            return FText::FromString(SelectedCategory);
                        })
                    ]
                ]
            ]

            + SVerticalBox::Slot().FillHeight(0.43f).Padding(0, 0, 0, 8)
            [
                SAssignNew(ActorListView, SShotActorListView)
                .ListItemsSource(&VisibleActorItems)
                .OnGenerateRow(this, &SLightLinkingPanel::GenerateActorRow)
                .OnSelectionChanged(this, &SLightLinkingPanel::OnActorSelectionChanged)
                .SelectionMode(ESelectionMode::Single)
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 4)
            [
                SNew(STextBlock)
                .Text(LOCTEXT("LightHeading", "LEVEL LIGHTS — MULTI-SELECT SUPPORTED"))
                .Font(FAppStyle::GetFontStyle("Bold"))
            ]

            + SVerticalBox::Slot().FillHeight(0.35f).Padding(0, 0, 0, 8)
            [
                SAssignNew(LightListView, SShotLightListView)
                .ListItemsSource(&VisibleLightItems)
                .OnGenerateRow(this, &SLightLinkingPanel::GenerateLightRow)
                .OnSelectionChanged(this, &SLightLinkingPanel::OnLightSelectionChanged)
                .SelectionMode(ESelectionMode::Multi)
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 8, 0)
                [
                    SNew(STextBlock).Text(LOCTEXT("ChannelLabel", "Target channel:"))
                ]
                + SHorizontalBox::Slot().AutoWidth().Padding(0, 0, 12, 0)
                [
                    SNew(SComboBox<TSharedPtr<FString>>)
                    .OptionsSource(&ChannelOptions)
                    .OnGenerateWidget_Lambda([](TSharedPtr<FString> Item)
                    {
                        return SNew(STextBlock).Text(FText::FromString(Item.IsValid() ? *Item : TEXT("Channel 1")));
                    })
                    .OnSelectionChanged_Lambda([this](TSharedPtr<FString> Item, ESelectInfo::Type)
                    {
                        if (Item.IsValid()) SelectedChannel = Item->EndsWith(TEXT("2")) ? 2 : 1;
                    })
                    [
                        SNew(STextBlock).Text_Lambda([this]()
                        {
                            return FText::FromString(SelectedChannel == 1 ? TEXT("Lighting Channel 1") : TEXT("Lighting Channel 2"));
                        })
                    ]
                ]
                + SHorizontalBox::Slot().FillWidth(1)
                [
                    SNew(STextBlock)
                    .AutoWrapText(true)
                    .Text(LOCTEXT("ChannelWarning", "Warning: actors sharing a channel share its light behavior. Applying a profile changes the selected actor and selected lights. Test on a duplicate shot first."))
                ]
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(STextBlock)
                .AutoWrapText(true)
                .Text_Lambda([this]()
                {
                    const FString ActorLabel = SelectedActor.IsValid() ? SelectedActor->Label : TEXT("None");
                    return FText::FromString(FString::Printf(TEXT("Target: %s | Selected lights: %d"), *ActorLabel, SelectedLights.Num()));
                })
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().FillWidth(1).Padding(0, 0, 6, 0)
                [
                    SNew(SButton)
                    .Text(LOCTEXT("Link", "Apply Link Profile"))
                    .OnClicked(this, &SLightLinkingPanel::OnLinkClicked)
                ]
                + SHorizontalBox::Slot().FillWidth(1).Padding(0, 0, 6, 0)
                [
                    SNew(SButton)
                    .Text(LOCTEXT("Unlink", "Unlink Selected Lights"))
                    .OnClicked(this, &SLightLinkingPanel::OnUnlinkClicked)
                ]
                + SHorizontalBox::Slot().AutoWidth()
                [
                    SNew(SButton)
                    .Text(LOCTEXT("SelectInEditor", "Select Actor"))
                    .OnClicked(this, &SLightLinkingPanel::OnSelectActorInEditorClicked)
                ]
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 4)
            [
                SNew(STextBlock)
                .Text(LOCTEXT("ShotConfig", "SHOT PROFILE"))
                .Font(FAppStyle::GetFontStyle("Bold"))
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 6)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().FillWidth(1)
                [
                    SAssignNew(ShotNameInput, SEditableTextBox)
                    .HintText(LOCTEXT("ShotNameHint", "Shot name, e.g. EP03_SH156"))
                ]
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 6)
            [
                SNew(SHorizontalBox)
                + SHorizontalBox::Slot().FillWidth(1).Padding(0, 0, 6, 0)
                [
                    SNew(SButton)
                    .Text(LOCTEXT("Save", "Save Profile"))
                    .OnClicked(this, &SLightLinkingPanel::OnSaveClicked)
                ]
                + SHorizontalBox::Slot().FillWidth(1)
                [
                    SNew(SButton)
                    .Text(LOCTEXT("Load", "Load + Apply Profile"))
                    .OnClicked(this, &SLightLinkingPanel::OnLoadClicked)
                ]
            ]

            + SVerticalBox::Slot().AutoHeight().Padding(0, 4, 0, 0)
            [
                SAssignNew(StatusText, STextBlock)
                .AutoWrapText(true)
                .Text(LOCTEXT("Status", "Ready."))
            ]
        ]
    ];

    RefreshAll();
}

bool SLightLinkingPanel::ActorIsLight(AActor* Actor) const
{
    return Actor && Actor->IsA<ALight>();
}

bool SLightLinkingPanel::ActorHasRenderableComponent(AActor* Actor) const
{
    if (!Actor || ActorIsLight(Actor)) return false;
    TArray<UPrimitiveComponent*> Components;
    Actor->GetComponents<UPrimitiveComponent>(Components);
    return Components.Num() > 0;
}

FString SLightLinkingPanel::CategorizeActor(AActor* Actor) const
{
    if (!Actor) return TEXT("Other");
    const FString Name = Actor->GetActorLabel().ToLower();
    const FString ClassName = Actor->GetClass()->GetName().ToLower();

    if (Name.Contains(TEXT("char")) || Name.Contains(TEXT("hero")) ||
        Name.Contains(TEXT("rig")) || Name.Contains(TEXT("cache")) ||
        ClassName.Contains(TEXT("geometrycache")) || ClassName.Contains(TEXT("skeletalmesh")))
        return TEXT("Character / Cache");

    if (Name.Contains(TEXT("set")) || Name.Contains(TEXT("env")) ||
        Name.Contains(TEXT("tree")) || Name.Contains(TEXT("building")) ||
        Name.Contains(TEXT("landscape")))
        return TEXT("Set / Environment");

    if (Name.Contains(TEXT("prop")) || Name.Contains(TEXT("geo")) ||
        Name.Contains(TEXT("mesh")) || ClassName.Contains(TEXT("staticmesh")))
        return TEXT("Prop");

    return TEXT("Other");
}

FString SLightLinkingPanel::GetLightType(AActor* Actor) const
{
    if (!Actor) return TEXT("Unknown");
    return Actor->GetClass()->GetName().Replace(TEXT("Actor"), TEXT(""));
}

void SLightLinkingPanel::RefreshAll()
{
    RefreshShotActors();
    RefreshShotLights();
    ApplySearchAndCategoryFilter();
    if (StatusText.IsValid())
        StatusText->SetText(FText::FromString(FString::Printf(TEXT("Found %d renderable shot actors and %d lights in the open level."), AllActorItems.Num(), AllLightItems.Num())));
}

void SLightLinkingPanel::RefreshShotActors()
{
    AllActorItems.Empty();
    UWorld* World = GetCurrentEditorWorld();
    if (!World) return;

    for (TActorIterator<AActor> It(World); It; ++It)
    {
        AActor* Actor = *It;
        if (!ActorHasRenderableComponent(Actor)) continue;
        AllActorItems.Add(MakeShared<FShotActorItem>(Actor, CategorizeActor(Actor)));
    }

    AllActorItems.Sort([](const TSharedPtr<FShotActorItem>& A, const TSharedPtr<FShotActorItem>& B)
    {
        if (!A.IsValid() || !B.IsValid()) return A.IsValid();
        if (A->Category != B->Category) return A->Category < B->Category;
        return A->Label < B->Label;
    });
}

void SLightLinkingPanel::RefreshShotLights()
{
    AllLightItems.Empty();
    UWorld* World = GetCurrentEditorWorld();
    if (!World) return;

    for (TActorIterator<AActor> It(World); It; ++It)
    {
        AActor* Actor = *It;
        if (!ActorIsLight(Actor)) continue;
        AllLightItems.Add(MakeShared<FShotLightItem>(Actor, GetLightType(Actor)));
    }

    AllLightItems.Sort([](const TSharedPtr<FShotLightItem>& A, const TSharedPtr<FShotLightItem>& B)
    {
        return A.IsValid() && B.IsValid() ? A->Label < B->Label : A.IsValid();
    });
}

void SLightLinkingPanel::ApplySearchAndCategoryFilter()
{
    VisibleActorItems.Empty();
    VisibleLightItems.Empty();

    for (const TSharedPtr<FShotActorItem>& Item : AllActorItems)
    {
        if (!Item.IsValid() || !Item->Actor.IsValid()) continue;
        const bool bCategoryMatch = SelectedCategory == TEXT("All") || Item->Category == SelectedCategory;
        const FString Haystack = (Item->Label + TEXT(" ") + Item->ClassName + TEXT(" ") + Item->Category).ToLower();
        const bool bSearchMatch = SearchText.IsEmpty() || Haystack.Contains(SearchText.ToLower());
        if (bCategoryMatch && bSearchMatch) VisibleActorItems.Add(Item);
    }

    for (const TSharedPtr<FShotLightItem>& Item : AllLightItems)
    {
        if (!Item.IsValid() || !Item->Actor.IsValid()) continue;
        const FString Haystack = (Item->Label + TEXT(" ") + Item->TypeName).ToLower();
        if (SearchText.IsEmpty() || Haystack.Contains(SearchText.ToLower())) VisibleLightItems.Add(Item);
    }

    if (ActorListView.IsValid()) ActorListView->RequestListRefresh();
    if (LightListView.IsValid()) LightListView->RequestListRefresh();
}

TSharedRef<ITableRow> SLightLinkingPanel::GenerateActorRow(TSharedPtr<FShotActorItem> Item, const TSharedRef<STableViewBase>& OwnerTable)
{
    const FString Label = Item.IsValid()
        ? FString::Printf(TEXT("[%s] %s  (%s)"), *Item->Category, *Item->Label, *Item->ClassName)
        : TEXT("<invalid actor>");
    return SNew(STableRow<TSharedPtr<FShotActorItem>>, OwnerTable)
    [
        SNew(STextBlock).Text(FText::FromString(Label))
    ];
}

TSharedRef<ITableRow> SLightLinkingPanel::GenerateLightRow(TSharedPtr<FShotLightItem> Item, const TSharedRef<STableViewBase>& OwnerTable)
{
    const FString Label = Item.IsValid()
        ? FString::Printf(TEXT("%s  —  %s"), *Item->Label, *Item->TypeName)
        : TEXT("<invalid light>");
    return SNew(STableRow<TSharedPtr<FShotLightItem>>, OwnerTable)
    [
        SNew(STextBlock).Text(FText::FromString(Label))
    ];
}

void SLightLinkingPanel::OnActorSelectionChanged(TSharedPtr<FShotActorItem> Item, ESelectInfo::Type)
{
    SelectedActor = Item;
    if (StatusText.IsValid() && Item.IsValid())
    {
        const TArray<FString>* Linked = ActorToLights.Find(Item->Label);
        FString LinkedText = Linked ? FString::Join(*Linked, TEXT(", ")) : TEXT("none in current profile");
        StatusText->SetText(FText::FromString(FString::Printf(TEXT("Target: %s | Saved-profile lights: %s"), *Item->Label, *LinkedText)));
    }
}

void SLightLinkingPanel::OnLightSelectionChanged(TSharedPtr<FShotLightItem> Item, ESelectInfo::Type)
{
    SelectedLights.Empty();
    if (LightListView.IsValid())
    {
        LightListView->GetSelectedItems(SelectedLights);
    }
}

void SLightLinkingPanel::OnSearchChanged(const FText& Text)
{
    SearchText = Text.ToString();
    ApplySearchAndCategoryFilter();
}

void SLightLinkingPanel::OnCategoryChanged(TSharedPtr<FString> NewCategory, ESelectInfo::Type)
{
    if (NewCategory.IsValid()) SelectedCategory = *NewCategory;
    ApplySearchAndCategoryFilter();
}

FReply SLightLinkingPanel::OnRefreshClicked()
{
    RefreshAll();
    return FReply::Handled();
}

void SLightLinkingPanel::ShowNotice(const FText& Message) const
{
    FMessageDialog::Open(EAppMsgType::Ok, Message);
}

bool SLightLinkingPanel::ApplyChannelProfile(AActor* TargetActor, const TArray<AActor*>& Lights, int32 Channel, bool bLink)
{
    if (!TargetActor || Lights.Num() == 0 || (Channel != 1 && Channel != 2)) return false;

    const FScopedTransaction Transaction(
        bLink ? LOCTEXT("ApplyLinkTransaction", "Apply Shot Light Link Profile")
              : LOCTEXT("RemoveLinkTransaction", "Remove Shot Light Links"));

    TargetActor->Modify();
    if (bLink)
    {
        SetActorChannel(TargetActor, Channel);
        for (AActor* Light : Lights) SetLightChannel(Light, Channel, true);
    }
    else
    {
        for (AActor* Light : Lights) SetLightChannel(Light, Channel, false);
        // Leave the target on its current channel so other light relationships are not silently reset.
    }
    return true;
}

FReply SLightLinkingPanel::OnLinkClicked()
{
    if (!SelectedActor.IsValid() || !SelectedActor->Actor.IsValid() || SelectedLights.Num() == 0)
    {
        ShowNotice(LOCTEXT("SelectTargetAndLights", "Select one target actor and one or more lights first."));
        return FReply::Handled();
    }

    const EAppReturnType::Type Result = FMessageDialog::Open(
        EAppMsgType::OkCancel,
        LOCTEXT("SharedChannelWarning", "This uses shared Unreal Lighting Channels, not independent Maya-style links. The target actor will be moved to the selected custom channel and the selected lights will be assigned to that channel. Other actors/lights sharing the same channel may also be affected. Continue?"));

    if (Result != EAppReturnType::Ok) return FReply::Handled();

    TArray<AActor*> LightActors;
    for (const TSharedPtr<FShotLightItem>& Item : SelectedLights)
        if (Item.IsValid() && Item->Actor.IsValid()) LightActors.Add(Item->Actor.Get());

    if (ApplyChannelProfile(SelectedActor->Actor.Get(), LightActors, SelectedChannel, true))
    {
        TArray<FString>& Names = ActorToLights.FindOrAdd(SelectedActor->Label);
        for (AActor* Light : LightActors)
        {
            if (!Names.Contains(Light->GetActorLabel())) Names.Add(Light->GetActorLabel());
        }
        ActorToChannel.Add(SelectedActor->Label, SelectedChannel);
        if (StatusText.IsValid()) StatusText->SetText(LOCTEXT("ProfileApplied", "Channel profile applied. Review the viewport and save the level."));
    }
    return FReply::Handled();
}

FReply SLightLinkingPanel::OnUnlinkClicked()
{
    if (!SelectedActor.IsValid() || !SelectedActor->Actor.IsValid() || SelectedLights.Num() == 0)
    {
        ShowNotice(LOCTEXT("SelectForUnlink", "Select one target actor and one or more lights first."));
        return FReply::Handled();
    }

    TArray<AActor*> LightActors;
    TArray<FString> NamesToRemove;
    for (const TSharedPtr<FShotLightItem>& Item : SelectedLights)
    {
        if (Item.IsValid() && Item->Actor.IsValid())
        {
            LightActors.Add(Item->Actor.Get());
            NamesToRemove.Add(Item->Label);
        }
    }

    if (ApplyChannelProfile(SelectedActor->Actor.Get(), LightActors, SelectedChannel, false))
    {
        if (TArray<FString>* Names = ActorToLights.Find(SelectedActor->Label))
            for (const FString& Name : NamesToRemove) Names->Remove(Name);
        if (StatusText.IsValid()) StatusText->SetText(LOCTEXT("ProfileUnlinked", "Selected lights have been returned to Lighting Channel 0. Check other shot lighting before saving."));
    }
    return FReply::Handled();
}

FReply SLightLinkingPanel::OnSaveClicked()
{
    if (!ShotNameInput.IsValid() || ShotNameInput->GetText().ToString().TrimStartAndEnd().IsEmpty())
    {
        ShowNotice(LOCTEXT("EnterShotName", "Enter a shot name before saving."));
        return FReply::Handled();
    }
    SaveProfile(ShotNameInput->GetText().ToString());
    return FReply::Handled();
}

FReply SLightLinkingPanel::OnLoadClicked()
{
    if (!ShotNameInput.IsValid() || ShotNameInput->GetText().ToString().TrimStartAndEnd().IsEmpty())
    {
        ShowNotice(LOCTEXT("EnterShotNameLoad", "Enter a shot name before loading."));
        return FReply::Handled();
    }
    if (LoadProfile(ShotNameInput->GetText().ToString()))
    {
        ShowNotice(LOCTEXT("ProfileLoaded", "Profile loaded. Existing actors/lights were matched by actor label. Review the viewport and save the level."));
    }
    else
    {
        ShowNotice(LOCTEXT("ProfileMissing", "Could not load that profile. Check the shot name and Saved/LightLinking folder."));
    }
    return FReply::Handled();
}

FReply SLightLinkingPanel::OnSelectActorInEditorClicked()
{
    if (!GEditor || !SelectedActor.IsValid() || !SelectedActor->Actor.IsValid()) return FReply::Handled();
    GEditor->SelectNone(false, true, false);
    GEditor->SelectActor(SelectedActor->Actor.Get(), true, true);
    return FReply::Handled();
}

FString SLightLinkingPanel::GetConfigPath(const FString& ShotName) const
{
    return FPaths::ProjectSavedDir() / TEXT("LightLinking") / (CleanShotName(ShotName) + TEXT(".json"));
}

void SLightLinkingPanel::SaveProfile(const FString& ShotName)
{
    const FString Path = GetConfigPath(ShotName);
    IFileManager::Get().MakeDirectory(*FPaths::GetPath(Path), true);

    TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
    Root->SetStringField(TEXT("ShotName"), CleanShotName(ShotName));
    TArray<TSharedPtr<FJsonValue>> ActorsArray;

    for (const TPair<FString, TArray<FString>>& Pair : ActorToLights)
    {
        TSharedRef<FJsonObject> ActorObject = MakeShared<FJsonObject>();
        ActorObject->SetStringField(TEXT("ActorLabel"), Pair.Key);
        ActorObject->SetNumberField(TEXT("Channel"), ActorToChannel.FindRef(Pair.Key));
        TArray<TSharedPtr<FJsonValue>> LightArray;
        for (const FString& LightName : Pair.Value)
            LightArray.Add(MakeShared<FJsonValueString>(LightName));
        ActorObject->SetArrayField(TEXT("Lights"), LightArray);
        ActorsArray.Add(MakeShared<FJsonValueObject>(ActorObject));
    }

    Root->SetArrayField(TEXT("Actors"), ActorsArray);
    FString JsonString;
    const TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&JsonString);
    FJsonSerializer::Serialize(Root, Writer);

    if (FFileHelper::SaveStringToFile(JsonString, *Path))
    {
        if (StatusText.IsValid()) StatusText->SetText(FText::FromString(TEXT("Saved profile: ") + Path));
    }
    else
    {
        ShowNotice(LOCTEXT("SaveFailed", "Failed to save the shot profile. Check write permissions."));
    }
}

bool SLightLinkingPanel::LoadProfile(const FString& ShotName)
{
    FString JsonString;
    if (!FFileHelper::LoadFileToString(JsonString, *GetConfigPath(ShotName))) return false;

    TSharedPtr<FJsonObject> Root;
    const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(JsonString);
    if (!FJsonSerializer::Deserialize(Reader, Root) || !Root.IsValid()) return false;

    ActorToLights.Empty();
    ActorToChannel.Empty();

    const TArray<TSharedPtr<FJsonValue>>* ActorsArray = nullptr;
    if (!Root->TryGetArrayField(TEXT("Actors"), ActorsArray) || !ActorsArray) return false;

    UWorld* World = GetCurrentEditorWorld();
    if (!World) return false;

    TMap<FString, AActor*> ActorsByLabel;
    for (TActorIterator<AActor> It(World); It; ++It)
        ActorsByLabel.Add(It->GetActorLabel(), *It);

    int32 Applied = 0;
    for (const TSharedPtr<FJsonValue>& Value : *ActorsArray)
    {
        const TSharedPtr<FJsonObject> Object = Value->AsObject();
        if (!Object.IsValid()) continue;

        FString ActorLabel;
        if (!Object->TryGetStringField(TEXT("ActorLabel"), ActorLabel)) continue;

        double ChannelNumber = 1.0;
        Object->TryGetNumberField(TEXT("Channel"), ChannelNumber);
        const int32 Channel = ChannelNumber == 2.0 ? 2 : 1;

        const TArray<TSharedPtr<FJsonValue>>* LightNames = nullptr;
        if (!Object->TryGetArrayField(TEXT("Lights"), LightNames) || !LightNames) continue;

        TArray<FString> Names;
        TArray<AActor*> LightActors;
        for (const TSharedPtr<FJsonValue>& LightValue : *LightNames)
        {
            const FString LightLabel = LightValue->AsString();
            Names.Add(LightLabel);
            if (AActor** Found = ActorsByLabel.Find(LightLabel))
                if ((*Found)->IsA<ALight>()) LightActors.Add(*Found);
        }

        ActorToLights.Add(ActorLabel, Names);
        ActorToChannel.Add(ActorLabel, Channel);

        if (AActor** Target = ActorsByLabel.Find(ActorLabel))
        {
            if (LightActors.Num() > 0)
            {
                SetActorChannel(*Target, Channel);
                for (AActor* Light : LightActors) SetLightChannel(Light, Channel, true);
                ++Applied;
            }
        }
    }

    if (StatusText.IsValid())
        StatusText->SetText(FText::FromString(FString::Printf(TEXT("Loaded profile. Applied %d actor profiles; missing names are retained in the profile data."), Applied)));
    return true;
}

#undef LOCTEXT_NAMESPACE