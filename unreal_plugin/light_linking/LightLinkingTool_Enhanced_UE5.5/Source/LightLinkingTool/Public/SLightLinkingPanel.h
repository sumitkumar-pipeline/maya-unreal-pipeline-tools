#pragma once

#include "CoreMinimal.h"
#include "Widgets/SCompoundWidget.h"
#include "Widgets/Views/SListView.h"
#include "Widgets/Input/SComboBox.h"
#include "GameFramework/Actor.h"

struct FShotActorItem
{
    TWeakObjectPtr<AActor> Actor;
    FString Label;
    FString Category;
    FString ClassName;

    FShotActorItem(AActor* InActor, const FString& InCategory)
        : Actor(InActor)
        , Label(InActor ? InActor->GetActorLabel() : FString())
        , Category(InCategory)
        , ClassName(InActor ? InActor->GetClass()->GetName() : FString())
    {}
};

struct FShotLightItem
{
    TWeakObjectPtr<AActor> Actor;
    FString Label;
    FString TypeName;

    FShotLightItem(AActor* InActor, const FString& InType)
        : Actor(InActor)
        , Label(InActor ? InActor->GetActorLabel() : FString())
        , TypeName(InType)
    {}
};

typedef SListView<TSharedPtr<FShotActorItem>> SShotActorListView;
typedef SListView<TSharedPtr<FShotLightItem>> SShotLightListView;

class SLightLinkingPanel : public SCompoundWidget
{
public:
    SLATE_BEGIN_ARGS(SLightLinkingPanel) {}
    SLATE_END_ARGS()

    void Construct(const FArguments& InArgs);

private:
    void RefreshShotActors();
    void RefreshShotLights();
    void RefreshAll();
    void RebuildActorRows();
    void RebuildLightRows();
    void UpdateSelectionSummary();

    FString CategorizeActor(AActor* Actor) const;
    bool ActorHasRenderableComponent(AActor* Actor) const;
    bool ActorIsLight(AActor* Actor) const;
    FString GetLightType(AActor* Actor) const;

    TSharedRef<ITableRow> GenerateActorRow(TSharedPtr<FShotActorItem> Item, const TSharedRef<STableViewBase>& OwnerTable);
    TSharedRef<ITableRow> GenerateLightRow(TSharedPtr<FShotLightItem> Item, const TSharedRef<STableViewBase>& OwnerTable);
    void OnActorSelectionChanged(TSharedPtr<FShotActorItem> Item, ESelectInfo::Type SelectInfo);
    void OnLightSelectionChanged(TSharedPtr<FShotLightItem> Item, ESelectInfo::Type SelectInfo);
    void OnSearchChanged(const FText& Text);
    void OnCategoryChanged(TSharedPtr<FString> NewCategory, ESelectInfo::Type SelectInfo);

    FReply OnRefreshClicked();
    FReply OnLinkClicked();
    FReply OnUnlinkClicked();
    FReply OnSaveClicked();
    FReply OnLoadClicked();
    FReply OnSelectActorInEditorClicked();

    bool ApplyChannelProfile(AActor* TargetActor, const TArray<AActor*>& SelectedLights, int32 Channel, bool bLink);
    void SaveProfile(const FString& ShotName);
    bool LoadProfile(const FString& ShotName);
    FString GetConfigPath(const FString& ShotName) const;
    void ShowNotice(const FText& Message) const;
    void ApplySearchAndCategoryFilter();

    TArray<TSharedPtr<FShotActorItem>> AllActorItems;
    TArray<TSharedPtr<FShotActorItem>> VisibleActorItems;
    TArray<TSharedPtr<FShotLightItem>> AllLightItems;
    TArray<TSharedPtr<FShotLightItem>> VisibleLightItems;

    TSharedPtr<SShotActorListView> ActorListView;
    TSharedPtr<SShotLightListView> LightListView;
    TSharedPtr<class SSearchBox> SearchBox;
    TSharedPtr<class SEditableTextBox> ShotNameInput;
    TSharedPtr<class STextBlock> SelectedActorText;
    TSharedPtr<class STextBlock> SelectedLightsText;
    TSharedPtr<class STextBlock> StatusText;
    TSharedPtr<SComboBox<TSharedPtr<FString>>> CategoryCombo;
    TArray<TSharedPtr<FString>> CategoryOptions;
    TArray<TSharedPtr<FString>> ChannelOptions;

    TSharedPtr<FShotActorItem> SelectedActor;
    TArray<TSharedPtr<FShotLightItem>> SelectedLights;
    FString SearchText;
    FString SelectedCategory;
    int32 SelectedChannel = 1;

    // Saved profile data: actor label -> linked light labels + chosen custom channel.
    TMap<FString, TArray<FString>> ActorToLights;
    TMap<FString, int32> ActorToChannel;
};