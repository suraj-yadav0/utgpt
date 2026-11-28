/*
 * SettingsPage.qml
 *
 * Exposes the active model selector, generation controls, free-storage status,
 * and a clearChat signal that Main.qml forwards to the chat page.
 */

import QtQuick 2.7
import QtQuick.Layouts 1.3
import QtQuick.Controls 2.2 as QQC2
import Lomiri.Components 1.3
import "../components"

Page {
    id: settingsPage
    signal toggleSidebar()
    signal showReleaseNotes()

    property string currentSection: ""
    property string themeMode: "system"


    header: PageHeader {
        id: settingsHeader
        title: settingsPage.currentSection === "" ? i18n.tr("Settings") :
               settingsPage.currentSection === "model" ? i18n.tr("Active Model") :
               settingsPage.currentSection === "engine" ? i18n.tr("Inference Engine") :
               settingsPage.currentSection === "vision" ? i18n.tr("Visual Perception") :
               settingsPage.currentSection === "generation" ? i18n.tr("Generation Settings") :
               settingsPage.currentSection === "performance" ? i18n.tr("Performance Settings") :
               settingsPage.currentSection === "battery" ? i18n.tr("Battery & Memory") :
               settingsPage.currentSection === "theme" ? i18n.tr("Theme") :
               settingsPage.currentSection === "websearch" ? i18n.tr("Web Search") : i18n.tr("Storage & History")

        StyleHints {
            backgroundColor: root.themeColor
            foregroundColor: "white"
        }
        leadingActionBar.numberOfSlots: 1
        leadingActionBar.actions: [
            Action {
                iconName: settingsPage.currentSection === "" ? "navigation-menu" : "back"
                text: settingsPage.currentSection === "" ? i18n.tr("Menu") : i18n.tr("Back")
                visible: true
                onTriggered: {
                    if (settingsPage.currentSection === "") {
                        settingsPage.toggleSidebar()
                    } else {
                        settingsPage.currentSection = ""
                    }
                }
            }
        ]
        NavigationRow {
            anchors.right: parent.right
            anchors.rightMargin: units.gu(1.5)
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    property var python
    property bool backendReady: false
    property string selectedModel: ""
    property string engineStatus: "checking"
    property string engineError: ""
    property bool mirageVisionEnabled: true
    property string mirageStatus: "checking"
    property string mirageError: ""
    property int mirageProgress: 0
    property real mirageSizeMb: 0.0
    
    onSelectedModelChanged: {
        var info = getModelInfo(selectedModel)
        var limit = info ? info.maxContext : 2048
        if (maxTokens > limit) {
            maxTokens = limit
        }
    }

    property real temperature: 0.7
    property int maxTokens: 512
    property int threads: 4
    property int ctxSize: 2048
    property string flashAttn: "auto"
    property string kvCache: "f16"
    property bool batterySaver: false
    property int autoUnloadMinutes: 10
    property bool webSearchEnabled: false
    property string webSearchMode: "auto"
    property string freeStorage: i18n.tr("Checking storage...")
    property string backupStatusText: ""
    property var availableModels: root.availableModels

    onBatterySaverChanged: {
        if (root.batterySaver !== batterySaver) {
            root.batterySaver = batterySaver
        }
    }
    onAutoUnloadMinutesChanged: {
        if (root.autoUnloadMinutes !== autoUnloadMinutes) {
            root.autoUnloadMinutes = autoUnloadMinutes
        }
    }

    signal clearChat()

    function refreshModels() {
        root.refreshModels()
    }

    function refreshStorage() {
        python.call("backend.get_free_storage", [], function(result) {
            freeStorage = result || i18n.tr("Storage unavailable")
        })
    }

    function refreshEngineStatus() {
        if (!backendReady) return;
        python.call("backend.get_inference_engine_status", [], function(result) {
            if (result) {
                engineStatus = result.status
                engineError = result.error
            }
        })
    }

    function refreshMirageStatus() {
        if (!backendReady) return;
        python.call("backend.get_mirage_status", [], function(result) {
            if (result) {
                mirageStatus = result.status || "not_downloaded"
                mirageError = result.error || ""
                mirageProgress = result.progress || 0
                mirageSizeMb = result.size_mb || 0.0
            }
        })
    }

    Connections {
        target: python

        function onReceived(result) {
            var data = (result && result.length > 0) ? result[0] : null
            if (!data || !data.event || !data.payload) {
                return
            }

            if (data.event === "inference_engine_status") {
                settingsPage.engineStatus = data.payload.status || ""
                settingsPage.engineError = data.payload.error || ""
            } else if (data.event === "mirage_status") {
                settingsPage.mirageStatus = data.payload.status || "not_downloaded"
                settingsPage.mirageError = data.payload.error || ""
                settingsPage.mirageProgress = data.payload.progress || 0
                settingsPage.mirageSizeMb = data.payload.size_mb || 0.0
            }
        }
    }

    function getModelInfo(filename) {
        if (!filename) return null;
        var fn = filename.toLowerCase();

        if (root.modelCatalog) {
            for (var i = 0; i < root.modelCatalog.length; i++) {
                var item = root.modelCatalog[i];
                if (item.filename && item.filename.toLowerCase() === fn) {
                    return item;
                }
            }
        }

        return {
            name: filename,
            developer: "Unknown",
            size: "-",
            context: "2,048 tokens",
            maxContext: 2048,
            quant: "GGUF",
            usage: "General inference"
        };
    }

    onBackendReadyChanged: {
        if (backendReady) {
            refreshModels()
            refreshStorage()
            refreshEngineStatus()
            refreshMirageStatus()
        }
    }

    onVisibleChanged: {
        if (visible) {
            if (backendReady) {
                refreshModels()
                refreshStorage()
                refreshEngineStatus()
                refreshMirageStatus()
            }
        } else {
            currentSection = ""
        }
    }

    Rectangle {
        anchors.fill: parent
        color: root.bgColor
        z: -1
    }

    Flickable {
        anchors.top: settingsHeader.bottom
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        contentWidth: width
        contentHeight: settingsColumn.height + units.gu(4)
        clip: true

        Column {
            id: settingsColumn
            width: parent.width - units.gu(4)
            anchors {
                left: parent.left
                right: parent.right
                top: parent.top
                margins: units.gu(2)
            }
            spacing: units.gu(2)

            // MAIN SETTINGS LIST
            StyledListView {
                id: listMenuContainer
                width: parent.width
                expandToContent: true
                visible: settingsPage.currentSection === ""

                function sectionSubtitle(section) {
                    if (section === "model") {
                        return settingsPage.selectedModel ? settingsPage.selectedModel : i18n.tr("None selected")
                    } else if (section === "engine") {
                        return settingsPage.engineStatus === "ready" ? i18n.tr("Ready") :
                               (settingsPage.engineStatus === "downloading" ? i18n.tr("Downloading...") : i18n.tr("Not installed"))
                    } else if (section === "vision") {
                        return settingsPage.mirageVisionEnabled ?
                               (settingsPage.mirageStatus === "ready" ? i18n.tr("Enabled (Ready)") : i18n.tr("Enabled")) :
                               i18n.tr("Off")
                    } else if (section === "generation") {
                        return i18n.tr("Temp %1 · Max %2 tokens").arg(settingsPage.temperature.toFixed(2)).arg(settingsPage.maxTokens)
                    } else if (section === "performance") {
                        return i18n.tr("%1 threads · %2 ctx · %3").arg(settingsPage.threads).arg(settingsPage.ctxSize).arg(settingsPage.kvCache)
                    } else if (section === "battery") {
                        if (settingsPage.batterySaver) return i18n.tr("Battery Saver On")
                        return settingsPage.autoUnloadMinutes > 0 ? i18n.tr("Auto-unload: %1 min").arg(settingsPage.autoUnloadMinutes) : i18n.tr("Auto-unload: Never")
                    } else if (section === "theme") {
                        return settingsPage.themeMode === "light" ? i18n.tr("Light") :
                               (settingsPage.themeMode === "dark" ? i18n.tr("Dark") : i18n.tr("System"))
                    } else if (section === "websearch") {
                        return settingsPage.webSearchMode === "on" ? i18n.tr("Always On") :
                               (settingsPage.webSearchMode === "off" ? i18n.tr("Off") : i18n.tr("Auto"))
                    } else if (section === "storage") {
                        return settingsPage.freeStorage
                    } else if (section === "releasenotes") {
                        return root.currentVersion ? ("v" + root.currentVersion) : ""
                    }
                    return ""
                }

                model: ListModel {
                    ListElement { title: "Active Model"; icon: "message"; section: "model" }
                    ListElement { title: "Inference Engine"; icon: "package-x-generic-symbolic"; section: "engine" }
                    ListElement { title: "Visual Perception"; icon: "stock_image"; section: "vision" }
                    ListElement { title: "Generation Settings"; icon: "settings"; section: "generation" }
                    ListElement { title: "Performance Settings"; icon: "reload"; section: "performance" }
                    ListElement { title: "Battery & Memory"; icon: "battery-good-symbolic"; section: "battery" }
                    ListElement { title: "Theme"; icon: "preferences-desktop-display-symbolic"; section: "theme" }
                    ListElement { title: "Web Search"; icon: "stock_website"; section: "websearch" }
                    ListElement { title: "Storage & History"; icon: "delete"; section: "storage" }
                    ListElement { title: "What's New & Release Notes"; icon: "info"; section: "releasenotes" }
                }


                delegate: Item {
                    width: listMenuContainer.width
                    height: units.gu(8.0)

                    Rectangle {
                        anchors.fill: parent
                        color: mouseArea.pressed ? (root.isDark ? "#2A2A2A" : "#E2E8F0") : (mouseArea.containsMouse ? (root.isDark ? "#242424" : "#F1F5F9") : "transparent")
                        Behavior on color { ColorAnimation { duration: 100 } }
                    }

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: units.gu(2)
                        anchors.rightMargin: units.gu(2)
                        spacing: units.gu(2)

                        Icon {
                            name: model.icon
                            width: units.gu(2.6)
                            height: units.gu(2.6)
                            color: root.themeTextColor
                            Layout.alignment: Qt.AlignVCenter
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                            spacing: units.gu(0.2)

                            Label {
                                text: i18n.tr(model.title)
                                color: root.primaryTextColor
                                font.bold: true
                                fontSize: "medium"
                                Layout.fillWidth: true
                            }

                            Label {
                                text: listMenuContainer.sectionSubtitle(model.section)
                                color: root.secondaryTextColor
                                fontSize: "x-small"
                                elide: Text.ElideRight
                                visible: text !== ""
                                Layout.fillWidth: true
                            }
                        }

                        Icon {
                            name: "next"
                            width: units.gu(2.0)
                            height: units.gu(2.0)
                            color: root.secondaryTextColor
                            Layout.alignment: Qt.AlignVCenter
                        }
                    }

                    Rectangle {
                        anchors.left: parent.left
                        anchors.leftMargin: units.gu(6.6)
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: 1
                        color: root.isDark ? "#2D2D2D" : "#E2E8F0"
                        visible: index < listMenuContainer.model.count - 1
                    }

                    MouseArea {
                        id: mouseArea
                        anchors.fill: parent
                        hoverEnabled: true
                        onClicked: {
                            if (model.section === "releasenotes") {
                                settingsPage.showReleaseNotes()
                            } else {
                                settingsPage.currentSection = model.section
                            }
                        }
                    }
                }
            }

            // Card 1: Active Model
            Rectangle {
                width: parent.width
                height: activeModelColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "model"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: activeModelColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1)

                    Label {
                        text: i18n.tr("Active Model")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    Label {
                        text: i18n.tr("No models downloaded yet")
                        visible: settingsPage.availableModels.length === 0
                        color: root.secondaryTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: modelSelector
                        width: parent.width
                        visible: settingsPage.availableModels.length > 0
                        model: settingsPage.availableModels
                        currentIndex: settingsPage.availableModels.indexOf(settingsPage.selectedModel)

                        onActivated: {
                            if (currentIndex >= 0 && currentIndex < settingsPage.availableModels.length) {
                                settingsPage.selectedModel = settingsPage.availableModels[currentIndex]
                            }
                        }
                    }
                }
            }

            // Card 1b: Model Specifications
            Rectangle {
                width: parent.width
                height: modelSpecsColumn.implicitHeight + units.gu(3)
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)
                visible: settingsPage.currentSection === "model" && settingsPage.selectedModel !== ""

                Column {
                    id: modelSpecsColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.2)

                    Label {
                        text: i18n.tr("Model Specifications")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    GridLayout {
                        columns: 2
                        width: parent.width
                        columnSpacing: units.gu(2)
                        rowSpacing: units.gu(0.8)
                        
                        property var info: settingsPage.getModelInfo(settingsPage.selectedModel)

                        Label {
                            text: i18n.tr("Model Name:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                        }
                        Label {
                            text: parent.info ? parent.info.name : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                        }

                        Label {
                            text: i18n.tr("Developer:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                        }
                        Label {
                            text: parent.info ? parent.info.developer : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                        }

                        Label {
                            text: i18n.tr("File Size:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                        }
                        Label {
                            text: parent.info ? parent.info.size : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                        }

                        Label {
                            text: i18n.tr("Context Window:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                        }
                        Label {
                            text: parent.info ? parent.info.context : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                        }

                        Label {
                            text: i18n.tr("Quantization:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                        }
                        Label {
                            text: parent.info ? parent.info.quant : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                        }

                        Label {
                            text: i18n.tr("Recommended For:")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            font.bold: true
                            Layout.alignment: Qt.AlignTop
                        }
                        Label {
                            text: parent.info ? parent.info.usage : ""
                            color: root.primaryTextColor
                            fontSize: "small"
                            wrapMode: Text.Wrap
                        }
                    }
                }
            }

            // Card: Inference Engine Status
            Rectangle {
                width: parent.width
                height: engineStatusColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "engine"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: engineStatusColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Inference Engine")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    RowLayout {
                        width: parent.width
                        spacing: units.gu(1)

                        Rectangle {
                            width: units.gu(1.2)
                            height: units.gu(1.2)
                            radius: height / 2
                            color: engineStatus === "ready" ? "#22C55E" : (engineStatus === "downloading" ? "#3B82F6" : "#EF4444")
                            Layout.alignment: Qt.AlignVCenter
                        }

                        Label {
                            text: {
                                if (engineStatus === "ready") return i18n.tr("Ready");
                                if (engineStatus === "downloading") return i18n.tr("Downloading...");
                                if (engineStatus === "error") return i18n.tr("Error");
                                return i18n.tr("Not Downloaded");
                            }
                            font.bold: true
                            color: root.bodyTextColor
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                        }

                        Button {
                            text: engineStatus === "error" ? i18n.tr("Retry") : i18n.tr("Download")
                            visible: engineStatus !== "ready" && engineStatus !== "downloading"
                            color: root.themeColor
                            onClicked: {
                                python.call("backend.start_inference_engine_download", [], function(success) {
                                    refreshEngineStatus()
                                })
                            }
                        }
                        
                        ActivityIndicator {
                            running: engineStatus === "downloading"
                            visible: engineStatus === "downloading"
                            width: units.gu(2)
                            height: units.gu(2)
                        }
                    }

                    Label {
                        text: engineError
                        color: "#EF4444"
                        fontSize: "small"
                        wrapMode: Text.Wrap
                        width: parent.width
                        visible: engineStatus === "error" && engineError !== ""
                    }

                    Label {
                        text: i18n.tr("Required to run local .gguf models on your device.")
                        color: root.secondaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                        visible: engineStatus !== "ready"
                    }
                }
            }

            // Card: Visual Perception Settings
            Rectangle {
                width: parent.width
                height: visionStatusColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "vision"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: visionStatusColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Visual Perception (Mirage)")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    // Enable/Disable Toggle
                    RowLayout {
                        width: parent.width
                        spacing: units.gu(1)

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: units.gu(0.3)

                            Label {
                                text: i18n.tr("Enable Visual Perception")
                                font.bold: true
                                color: root.bodyTextColor
                            }

                            Label {
                                text: i18n.tr("Allow attaching images and grounding responses in visual analysis.")
                                color: root.tertiaryTextColor
                                fontSize: "x-small"
                                wrapMode: Text.Wrap
                                Layout.fillWidth: true
                            }
                        }

                        Switch {
                            checked: settingsPage.mirageVisionEnabled
                            onCheckedChanged: {
                                settingsPage.mirageVisionEnabled = checked
                            }
                        }
                    }

                    Rectangle {
                        width: parent.width
                        height: 1
                        color: root.cardBorderColor
                    }

                    Label {
                        text: i18n.tr("Mirage Vision Model (~22 MB)")
                        font.bold: true
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    RowLayout {
                        width: parent.width
                        spacing: units.gu(1)

                        Rectangle {
                            width: units.gu(1.2)
                            height: units.gu(1.2)
                            radius: height / 2
                            color: mirageStatus === "ready" ? "#22C55E" : (mirageStatus === "downloading" ? "#3B82F6" : "#EF4444")
                            Layout.alignment: Qt.AlignVCenter
                        }

                        Label {
                            text: {
                                if (mirageStatus === "ready") {
                                    return i18n.tr("Ready (%1 MB)").arg(mirageSizeMb > 0 ? mirageSizeMb : "22");
                                }
                                if (mirageStatus === "downloading") {
                                    return mirageProgress > 0 ? i18n.tr("Downloading (%1%)...").arg(mirageProgress) : i18n.tr("Downloading...");
                                }
                                if (mirageStatus === "error") return i18n.tr("Error");
                                return i18n.tr("Not Downloaded (~22 MB)");
                            }
                            font.bold: true
                            color: root.bodyTextColor
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                        }

                        Button {
                            text: mirageStatus === "error" ? i18n.tr("Retry") : i18n.tr("Download")
                            visible: mirageStatus !== "ready" && mirageStatus !== "downloading"
                            color: root.themeColor
                            onClicked: {
                                python.call("backend.start_mirage_download", [], function(success) {
                                    refreshMirageStatus()
                                })
                            }
                        }

                        Button {
                            text: i18n.tr("Delete")
                            visible: mirageStatus === "ready"
                            color: "#EF4444"
                            onClicked: {
                                python.call("backend.delete_mirage_model", [], function(success) {
                                    refreshMirageStatus()
                                })
                            }
                        }

                        ActivityIndicator {
                            running: mirageStatus === "downloading"
                            visible: mirageStatus === "downloading"
                            width: units.gu(2)
                            height: units.gu(2)
                        }
                    }

                    Label {
                        visible: mirageStatus === "error" && mirageError.length > 0
                        text: mirageError
                        color: "#EF4444"
                        fontSize: "small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }

                    Label {
                        text: i18n.tr("Cactus Mirage is an ultra-compact ~22 MB vision model. When downloaded and enabled, your local models can perceive attached images, read text via OCR, and identify objects in photos.")
                        color: root.tertiaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }
                }
            }

            // Card 2: Generation Settings
            Rectangle {
                width: parent.width
                height: genSettingsColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "generation"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: genSettingsColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Generation Settings")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    Label {
                        text: i18n.tr("Temperature") + ": " + settingsPage.temperature.toFixed(1)
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    Slider {
                        id: temperatureSlider
                        width: parent.width
                        minimumValue: 0.1
                        maximumValue: 1.0
                        stepSize: 0.1
                        value: settingsPage.temperature
                        live: true

                        onValueChanged: {
                            settingsPage.temperature = value
                        }
                    }

                    Label {
                        text: i18n.tr("Max response length") + ": " + settingsPage.maxTokens + i18n.tr(" tokens")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    Slider {
                        id: maxTokensSlider
                        width: parent.width
                        minimumValue: 50
                        maximumValue: {
                            var info = settingsPage.getModelInfo(settingsPage.selectedModel)
                            return info ? info.maxContext : 2048
                        }
                        stepSize: 50
                        value: settingsPage.maxTokens
                        live: true

                        onValueChanged: {
                            settingsPage.maxTokens = value
                        }
                    }
                }
            }

            // Card 2b: Performance Settings
            Rectangle {
                width: parent.width
                height: perfSettingsColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "performance"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: perfSettingsColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Performance Settings")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    Label {
                        text: i18n.tr("CPU Threads") + ": " + settingsPage.threads
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    Slider {
                        id: threadsSlider
                        width: parent.width
                        minimumValue: 1
                        maximumValue: 8
                        value: settingsPage.threads
                        live: true

                        onValueChanged: {
                            var snapped = Math.round(value)
                            if (snapped !== value) {
                                value = snapped
                                return
                            }
                            settingsPage.threads = snapped
                        }
                    }
                    
                    Label {
                        text: i18n.tr("Recommended: 4 threads on octa-core devices to avoid overheating and thermal throttling.")
                        color: root.tertiaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }

                    Label {
                        text: i18n.tr("Context Size Limit")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: ctxSelector
                        width: parent.width
                        model: ["512", "1024", "2048", "4096", "8192"]
                        currentIndex: {
                            var idx = model.indexOf(settingsPage.ctxSize.toString())
                            return idx >= 0 ? idx : 2 // Default to 2048
                        }
                        onActivated: {
                            settingsPage.ctxSize = parseInt(model[currentIndex])
                        }
                    }

                    Label {
                        text: i18n.tr("Flash Attention")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: faSelector
                        width: parent.width
                        model: ["auto", "on", "off"]
                        currentIndex: model.indexOf(settingsPage.flashAttn) >= 0 ? model.indexOf(settingsPage.flashAttn) : 0
                        onActivated: {
                            settingsPage.flashAttn = model[currentIndex]
                        }
                    }

                    Label {
                        text: i18n.tr("KV Cache Quantization")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: kvSelector
                        width: parent.width
                        model: ["f16", "q8_0", "q4_0"]
                        currentIndex: model.indexOf(settingsPage.kvCache) >= 0 ? model.indexOf(settingsPage.kvCache) : 0
                        onActivated: {
                            settingsPage.kvCache = model[currentIndex]
                        }
                    }

                    Label {
                        text: i18n.tr("Recommended: q8_0 or q4_0 to significantly reduce memory transfer and speed up token generation on mobile CPUs.")
                        color: root.tertiaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }
                }
            }

            // Card 2c: Battery & Memory Settings
            Rectangle {
                width: parent.width
                height: batterySettingsColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "battery"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: batterySettingsColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Battery & Memory")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    RowLayout {
                        width: parent.width
                        spacing: units.gu(1)

                        Column {
                            Layout.fillWidth: true
                            Label {
                                text: i18n.tr("Battery Saver Mode")
                                color: root.bodyTextColor
                                fontSize: "small"
                            }
                            Label {
                                text: i18n.tr("Caps threads (2), context (1024), and reply length (256) to reduce heat and battery drain.")
                                color: root.tertiaryTextColor
                                fontSize: "x-small"
                                wrapMode: Text.Wrap
                                width: parent.width
                            }
                        }

                        Switch {
                            id: batterySaverSwitch
                            checked: settingsPage.batterySaver
                            onCheckedChanged: {
                                settingsPage.batterySaver = checked
                            }
                        }
                    }

                    Label {
                        text: i18n.tr("Auto-Unload Idle Model")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: autoUnloadSelector
                        width: parent.width
                        model: [
                            i18n.tr("Never"),
                            i18n.tr("2 minutes"),
                            i18n.tr("5 minutes"),
                            i18n.tr("10 minutes"),
                            i18n.tr("30 minutes")
                        ]
                        property var values: [0, 2, 5, 10, 30]
                        currentIndex: {
                            var idx = values.indexOf(settingsPage.autoUnloadMinutes)
                            return idx >= 0 ? idx : 3
                        }
                        onActivated: {
                            settingsPage.autoUnloadMinutes = values[currentIndex]
                        }
                    }

                    Button {
                        width: parent.width
                        text: i18n.tr("Unload Model from RAM")
                        onClicked: {
                            python.call("backend.unload_model", [], function() {})
                        }
                    }
                }
            }

            // Card: Theme Settings
            Rectangle {
                width: parent.width
                height: themeSettingsColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "theme"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: themeSettingsColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Theme Mode")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    StyledComboBox {
                        id: themeSelector
                        width: parent.width
                        model: [i18n.tr("System"), i18n.tr("Light"), i18n.tr("Dark")]
                        currentIndex: {
                            if (settingsPage.themeMode === "light") return 1;
                            if (settingsPage.themeMode === "dark") return 2;
                            return 0; // "system"
                        }
                        onActivated: {
                            if (currentIndex === 1) {
                                settingsPage.themeMode = "light"
                            } else if (currentIndex === 2) {
                                settingsPage.themeMode = "dark"
                            } else {
                                settingsPage.themeMode = "system"
                            }
                        }
                    }
                }
            }

            // Card: Web Search Settings
            Rectangle {
                width: parent.width
                height: webSearchColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "websearch"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: webSearchColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1.5)

                    Label {
                        text: i18n.tr("Web Search Integration")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    Label {
                        text: i18n.tr("Search Mode")
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    StyledComboBox {
                        id: webSearchModeSelector
                        width: parent.width
                        model: [i18n.tr("Auto (smart detection)"), i18n.tr("Always On"), i18n.tr("Off")]
                        currentIndex: {
                            if (settingsPage.webSearchMode === "on") return 1;
                            if (settingsPage.webSearchMode === "off") return 2;
                            return 0; // "auto"
                        }
                        onActivated: {
                            if (currentIndex === 0) {
                                settingsPage.webSearchMode = "auto"
                                settingsPage.webSearchEnabled = true
                            } else if (currentIndex === 1) {
                                settingsPage.webSearchMode = "on"
                                settingsPage.webSearchEnabled = true
                            } else {
                                settingsPage.webSearchMode = "off"
                                settingsPage.webSearchEnabled = false
                            }
                        }
                    }

                    Label {
                        text: i18n.tr("Auto mode intelligently detects queries that need real-time data (e.g. current events, weather, latest news) and queries DuckDuckGo only when necessary, saving battery and time.")
                        color: root.tertiaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }
                }
            }

            // Card 3: Storage
            Rectangle {
                width: parent.width
                height: storageColumn.implicitHeight + units.gu(3)
                visible: settingsPage.currentSection === "storage"
                color: root.cardColor
                border.color: root.cardBorderColor
                border.width: 1
                radius: units.gu(1.5)

                Column {
                    id: storageColumn
                    anchors.fill: parent
                    anchors.margins: units.gu(1.5)
                    spacing: units.gu(1)

                    Label {
                        text: i18n.tr("Storage")
                        font.bold: true
                        color: root.primaryTextColor
                    }

                    Label {
                        text: settingsPage.freeStorage
                        color: root.bodyTextColor
                        fontSize: "small"
                    }

                    Button {
                        width: parent.width
                        text: i18n.tr("Export All Chats (JSON Backup)")
                        color: root.themeColor
                        onClicked: {
                            python.call("backend.export_all_sessions", [], function(res) {
                                if (res && res.ok) {
                                    settingsPage.backupStatusText = i18n.tr("Saved %1 chats to %2").arg(res.count).arg(res.path)
                                } else {
                                    settingsPage.backupStatusText = (res && res.error) ? res.error : i18n.tr("Export failed")
                                }
                            })
                        }
                    }

                    Button {
                        width: parent.width
                        text: i18n.tr("Import Chats (JSON)")
                        onClicked: {
                            backupImportLoader.source = root.isDesktop ? "../components/DesktopFilePicker.qml" : "../components/LomiriFilePicker.qml"
                            if (backupImportLoader.item) {
                                backupImportLoader.item.open()
                            }
                        }
                    }

                    Label {
                        visible: settingsPage.backupStatusText !== ""
                        text: settingsPage.backupStatusText
                        color: root.secondaryTextColor
                        fontSize: "x-small"
                        wrapMode: Text.Wrap
                        width: parent.width
                    }

                    Loader {
                        id: backupImportLoader
                        onLoaded: {
                            if (item) {
                                if (item.hasOwnProperty("title")) item.title = i18n.tr("Select Chat Backup JSON")
                                if (item.hasOwnProperty("nameFilters")) item.nameFilters = ["JSON files (*.json)", "All files (*)"]
                                item.fileSelected.connect(function(fileUrl) {
                                    python.call("backend.import_sessions_json", [fileUrl], function(res) {
                                        if (res && res.ok) {
                                            settingsPage.backupStatusText = i18n.tr("Imported %1 conversation(s).").arg(res.imported)
                                            root.refreshSessions()
                                        } else {
                                            settingsPage.backupStatusText = (res && res.error) ? res.error : i18n.tr("Import failed")
                                        }
                                    })
                                })
                                item.open()
                            }
                        }
                    }
                }
            }


            Button {
                width: parent.width
                visible: settingsPage.currentSection === "storage"
                text: i18n.tr("Clear chat history")
                color: "#C7162B"
                onClicked: settingsPage.clearChat()
            }
        }
    }
}
