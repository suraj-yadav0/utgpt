/*
 * DownloadPage.qml
 *
 * Shows the built-in UTGPT model catalog, starts GGUF downloads through the
 * Python backend, and reflects progress/ready state for each model card.
 */

import QtQuick 2.7
import QtQuick.Layouts 1.3
import Lomiri.Components 1.3
import "../components"

Page {
    id: downloadPage
    signal toggleSidebar()

    header: PageHeader {
        id: downloadHeader
        title: i18n.tr("Download Models")
        StyleHints {
            backgroundColor: root.themeColor
            foregroundColor: "white"
        }
        leadingActionBar.numberOfSlots: 1
        leadingActionBar.actions: [
            Action {
                iconName: "navigation-menu"
                text: i18n.tr("Menu")
                visible: true
                onTriggered: downloadPage.toggleSidebar()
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
    property string activeFilter: "all"
    property string sortOrder: "default"

    function parseSizeMb(sizeStr) {
        if (!sizeStr) return 1500
        var s = String(sizeStr).toLowerCase().replace("~", "").trim()
        var num = parseFloat(s)
        if (isNaN(num)) return 1500
        if (s.indexOf("gb") >= 0) return num * 1024
        return num
    }

    function updateDownloadStates(states) {
        for (var row = 0; row < modelsList.count; row++) {
            var item = modelsList.get(row)
            var state = states[item.filename]
            
            if (state) {
                if (state.status === "ready") {
                    modelsList.setProperty(row, "ready", true)
                    modelsList.setProperty(row, "downloading", false)
                    modelsList.setProperty(row, "paused", false)
                    modelsList.setProperty(row, "progress", 1.0)
                } else if (state.status === "downloading") {
                    modelsList.setProperty(row, "ready", false)
                    modelsList.setProperty(row, "downloading", true)
                    modelsList.setProperty(row, "paused", false)
                    if (state.requestId) {
                        modelsList.setProperty(row, "requestId", state.requestId)
                    }
                } else if (state.status === "paused") {
                    modelsList.setProperty(row, "ready", false)
                    modelsList.setProperty(row, "downloading", false)
                    modelsList.setProperty(row, "paused", true)
                    if (state.requestId) {
                        modelsList.setProperty(row, "requestId", state.requestId)
                    }
                }
            } else {
                modelsList.setProperty(row, "ready", false)
                modelsList.setProperty(row, "downloading", false)
                modelsList.setProperty(row, "paused", false)
                modelsList.setProperty(row, "progress", 0.0)
            }
        }
    }

    function refreshDownloadedModels() {
        python.call("backend.get_download_states", [], function(result) {
            downloadPage.updateDownloadStates(result || {})
        })
    }

    function startDownload(index) {
        var item = modelsList.get(index)
        var requestId = "download-" + index + "-" + Date.now()

        modelsList.setProperty(index, "requestId", requestId)
        modelsList.setProperty(index, "downloading", true)
        modelsList.setProperty(index, "paused", false)
        modelsList.setProperty(index, "ready", false)
        modelsList.setProperty(index, "progress", 0.0)

        python.call("backend.download_model", [item.name, item.url, requestId])
    }

    function pauseDownload(index) {
        var item = modelsList.get(index)
        if (item.requestId) {
            python.call("backend.pause_download", [item.requestId], function(result) {
                if (result) {
                    modelsList.setProperty(index, "downloading", false)
                    modelsList.setProperty(index, "paused", true)
                }
            })
        }
    }

    function resumeDownload(index) {
        var item = modelsList.get(index)
        var requestId = (item && item.requestId) ? item.requestId : ("download-" + index + "-" + Date.now())
        modelsList.setProperty(index, "requestId", requestId)
        modelsList.setProperty(index, "downloading", true)
        modelsList.setProperty(index, "paused", false)
        python.call("backend.download_model", [item.name, item.url, requestId])
    }

    function cancelDownload(index) {
        var item = modelsList.get(index)
        if (item.requestId) {
            python.call("backend.cancel_download", [item.requestId])
        }
        python.call("backend.clear_partial_download", [item.filename], function(result) {
            modelsList.setProperty(index, "downloading", false)
            modelsList.setProperty(index, "paused", false)
            modelsList.setProperty(index, "progress", 0.0)
            modelsList.setProperty(index, "requestId", "")
            downloadPage.refreshDownloadedModels()
            root.refreshModels()
        })
    }

    function deleteModel(index) {
        var item = modelsList.get(index)
        if (!item) return
        var modelName = item.name || item.filename
        python.call("backend.delete_model", [item.filename], function(result) {
            downloadPage.refreshDownloadedModels()
            root.refreshModels()
            if (result) {
                root.showNotification(
                    i18n.tr("Model Deleted"),
                    i18n.tr("Removed %1 from device storage.").arg(modelName)
                )
                if (downloadPage.activeFilter === "downloaded") {
                    downloadPage.populateModelsFromCatalog()
                }
            } else {
                root.showError(i18n.tr("Failed to delete %1.").arg(modelName))
            }
        })
    }

    function importModel(fileUrl) {
        python.call("backend.import_local_model", [fileUrl])
    }


    ListModel {
        id: modelsList
    }

    Connections {
        target: python

        function onReceived(result) {
            if (root.debugMode) {
                console.log("QML_LOG: DownloadPage received result type:", typeof result, "JSON:", JSON.stringify(result))
            }
            
            // PyOtherSide received signal passes arguments wrapped in a JavaScript array
            var data = (result && result.length > 0) ? result[0] : null
            if (!data || !data.event || !data.payload) {
                return
            }

            if (data.event === "import_start") {
                importOverlay.visible = true
                importFilenameLabel.text = data.payload.filename
                importProgressBar.value = 0
                importProgressLabel.text = "0%"
                return
            } else if (data.event === "import_progress") {
                importOverlay.visible = true
                importProgressBar.value = data.payload.progress
                importProgressLabel.text = data.payload.progress + "%"
                return
            } else if (data.event === "import_complete") {
                importOverlay.visible = false
                if (pickerLoader.item && typeof pickerLoader.item.finalizeTransfer === "function") {
                    pickerLoader.item.finalizeTransfer()
                }
                root.refreshModels()
                root.showNotification(i18n.tr("Import Successful"), i18n.tr("Successfully imported ") + data.payload.filename + i18n.tr(". You can now select it as the Active Model in Settings."))
                return
            } else if (data.event === "import_error") {
                importOverlay.visible = false
                if (pickerLoader.item && typeof pickerLoader.item.finalizeTransfer === "function") {
                    pickerLoader.item.finalizeTransfer()
                }
                root.showError(i18n.tr("Failed to import model: ") + data.payload.error)
                return
            }

            for (var index = 0; index < modelsList.count; index++) {
                var item = modelsList.get(index)
                if (item.requestId !== data.payload.requestId) {
                    continue
                }

                if (data.event === "download_progress") {
                    modelsList.setProperty(index, "progress", data.payload.progress)
                    modelsList.setProperty(index, "downloading", true)
                    modelsList.setProperty(index, "paused", false)
                } else if (data.event === "download_paused") {
                    modelsList.setProperty(index, "progress", data.payload.progress)
                    modelsList.setProperty(index, "downloading", false)
                    modelsList.setProperty(index, "paused", true)
                } else if (data.event === "download_complete") {
                    modelsList.setProperty(index, "progress", 1.0)
                    modelsList.setProperty(index, "downloading", false)
                    modelsList.setProperty(index, "paused", false)
                    modelsList.setProperty(index, "ready", true)
                    root.refreshModels()
                } else if (data.event === "download_error") {
                    modelsList.setProperty(index, "downloading", false)
                    modelsList.setProperty(index, "paused", false)
                    modelsList.setProperty(index, "progress", 0.0)
                }
                break
            }
        }
    }

    function populateModelsFromCatalog() {
        if (!root.modelCatalog || root.modelCatalog.length === 0) return;
        modelsList.clear();

        var filterText = "";
        try {
            if (typeof searchInput !== "undefined" && searchInput) {
                filterText = searchInput.text.toLowerCase().trim();
            }
        } catch(e) {}

        var downloadedSet = {}
        if (root.availableModels) {
            for (var d = 0; d < root.availableModels.length; d++) {
                downloadedSet[root.availableModels[d]] = true
            }
        }

        var filtered = [];
        for (var i = 0; i < root.modelCatalog.length; i++) {
            var item = root.modelCatalog[i];

            if (filterText.length > 0) {
                var nameMatch = (item.name && item.name.toLowerCase().indexOf(filterText) >= 0);
                var descMatch = (item.description && item.description.toLowerCase().indexOf(filterText) >= 0);
                var devMatch = (item.developer && item.developer.toLowerCase().indexOf(filterText) >= 0);
                var usageMatch = (item.usage && item.usage.toLowerCase().indexOf(filterText) >= 0);
                if (!nameMatch && !descMatch && !devMatch && !usageMatch) {
                    continue;
                }
            }

            if (downloadPage.activeFilter === "downloaded" && !downloadedSet[item.filename]) {
                continue;
            } else if (downloadPage.activeFilter === "recommended" && item.compatibility !== "green") {
                continue;
            } else if (downloadPage.activeFilter === "lightweight" && parseSizeMb(item.size) >= 1000) {
                continue;
            }

            filtered.push(item);
        }

        if (downloadPage.sortOrder === "smallest") {
            filtered.sort(function(a, b) {
                return parseSizeMb(a.size) - parseSizeMb(b.size);
            });
        } else if (downloadPage.sortOrder === "name") {
            filtered.sort(function(a, b) {
                return String(a.name || "").localeCompare(String(b.name || ""));
            });
        }

        for (var j = 0; j < filtered.length; j++) {
            var m = filtered[j];
            modelsList.append({
                name: m.name,
                filename: m.filename,
                size: m.size,
                description: m.description,
                url: m.url,
                progress: 0.0,
                downloading: false,
                paused: false,
                ready: false,
                requestId: "",
                compatibility: m.compatibility || "yellow",
                compatibilityText: m.compatibilityText || i18n.tr("Runs Fine")
            });
        }
        refreshDownloadedModels();
    }

    onBackendReadyChanged: {
        if (backendReady) {
            populateModelsFromCatalog()
            if (root.isDesktop) {
                console.log("QML_LOG: Backend ready. Running on desktop, loading DesktopFilePicker...")
                pickerLoader.source = "../components/DesktopFilePicker.qml"
            } else {
                console.log("QML_LOG: Backend ready. Running on device, loading LomiriFilePicker...")
                pickerLoader.source = "../components/LomiriFilePicker.qml"
            }
        }
    }
    
    onVisibleChanged: {
        if (visible && backendReady) {
            populateModelsFromCatalog()
        }
    }

    Connections {
        target: root
        function onModelCatalogChanged() {
            populateModelsFromCatalog()
        }
    }

    Rectangle {
        anchors.fill: parent
        color: root.bgColor
        z: -1
    }

    property int activeSourceTab: 0

    ColumnLayout {
        anchors.top: downloadHeader.bottom
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.topMargin: units.gu(1.5)
        spacing: units.gu(1.2)

        // Segmented Source Switcher: Catalog | HF & URL | Local Import
        Rectangle {
            Layout.fillWidth: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.preferredHeight: units.gu(5)
            color: root.cardColor
            border.color: root.cardBorderColor
            border.width: 1
            radius: units.gu(1.2)

            RowLayout {
                anchors.fill: parent
                anchors.margins: units.gu(0.4)
                spacing: units.gu(0.4)

                Repeater {
                    model: [
                        i18n.tr("Catalog"),
                        i18n.tr("HF & URL"),
                        i18n.tr("Import")
                    ]
                    delegate: Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: units.gu(0.9)
                        color: downloadPage.activeSourceTab === index ? root.themeColor : "transparent"

                        Label {
                            anchors.centerIn: parent
                            text: modelData
                            font.bold: downloadPage.activeSourceTab === index
                            fontSize: "small"
                            color: downloadPage.activeSourceTab === index ? "white" : root.bodyTextColor
                        }

                        MouseArea {
                            anchors.fill: parent
                            onClicked: downloadPage.activeSourceTab = index
                        }
                    }
                }
            }
        }

        // TAB 2: Import Local GGUF
        Rectangle {
            id: importLocalCard
            visible: downloadPage.activeSourceTab === 2
            Layout.fillWidth: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.preferredHeight: importLocalCol.implicitHeight + units.gu(3)
            color: root.isDark ? "#1A1A1A" : "#F8FAFC"
            border.color: root.cardBorderColor
            border.width: 1
            radius: units.gu(1.5)

            ColumnLayout {
                id: importLocalCol
                anchors.fill: parent
                anchors.margins: units.gu(2)
                spacing: units.gu(1.2)

                RowLayout {
                    Layout.fillWidth: true
                    spacing: units.gu(1.5)

                    Icon {
                        name: "document-open"
                        width: units.gu(3)
                        height: units.gu(3)
                        color: root.themeTextColor
                        Layout.alignment: Qt.AlignVCenter
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: units.gu(0.4)

                        Label {
                            text: i18n.tr("Import Local Model")
                            font.bold: true
                            color: root.primaryTextColor
                        }
                        Label {
                            text: i18n.tr("Copy a .gguf file from your Downloads or local storage into UTGPT.")
                            color: root.secondaryTextColor
                            fontSize: "small"
                            wrapMode: Text.Wrap
                            Layout.fillWidth: true
                        }
                    }
                }

                RowLayout {
                    spacing: units.gu(0.5)
                    Layout.fillWidth: true
                    Icon {
                        name: "info"
                        width: units.gu(1.6)
                        height: units.gu(1.6)
                        color: "#D97706"
                        Layout.alignment: Qt.AlignVCenter
                    }
                    Label {
                        text: i18n.tr("Use Instruct/Chat models. Avoid Base/autocompletion models.")
                        color: "#D97706"
                        fontSize: "x-small"
                        font.bold: true
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                }

                Button {
                    text: i18n.tr("Pick .gguf File")
                    color: root.themeColor
                    Layout.fillWidth: true
                    onClicked: {
                        if (pickerLoader.item) {
                            pickerLoader.item.open()
                        } else {
                            pickerLoader.source = "../components/LomiriFilePicker.qml"
                        }
                    }
                }
            }
        }

        Item {
            visible: downloadPage.activeSourceTab === 2
            Layout.fillHeight: true
        }

        // TAB 1: Custom Hugging Face Repo & Direct URL
        Rectangle {
            id: customSourceCard
            visible: downloadPage.activeSourceTab === 1
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.bottomMargin: units.gu(1.5)
            color: root.cardColor
            border.color: root.cardBorderColor
            border.width: 1
            radius: units.gu(1.5)

            property var hfFiles: []
            property string statusMsg: i18n.tr("Enter a Hugging Face repo (e.g. bartowski/Qwen2.5-0.5B-Instruct-GGUF) or a direct https://.../*.gguf link.")

            ColumnLayout {
                id: customSourceCol
                anchors.fill: parent
                anchors.margins: units.gu(1.5)
                spacing: units.gu(1.2)

                Label {
                    text: i18n.tr("Custom Hugging Face Repo or Direct .gguf URL")
                    font.bold: true
                    fontSize: "small"
                    color: root.primaryTextColor
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: units.gu(1)

                    TextField {
                        id: customSourceInput
                        Layout.fillWidth: true
                        placeholderText: i18n.tr("owner/repo or https://.../model.gguf")
                        hasClearButton: true
                    }

                    Button {
                        text: i18n.tr("Fetch")
                        color: root.themeColor
                        onClicked: {
                            var val = customSourceInput.text.trim()
                            if (!val) return
                            if (val.indexOf("https://") === 0 || val.indexOf("http://") === 0) {
                                customSourceCard.hfFiles = []
                                python.call("backend.download_model_from_url", [val, "", "custom-" + Date.now()], function(res) {
                                    if (res && res.ok) {
                                        customSourceCard.statusMsg = i18n.tr("Downloading %1...").arg(res.filename)
                                        downloadPage.refreshDownloadedModels()
                                    } else {
                                        customSourceCard.statusMsg = (res && res.error) ? res.error : i18n.tr("Invalid URL")
                                    }
                                })
                            } else {
                                customSourceCard.statusMsg = i18n.tr("Searching Hugging Face...")
                                python.call("backend.list_hf_gguf_files", [val], function(res) {
                                    if (res && res.ok) {
                                        customSourceCard.hfFiles = res.files || []
                                        customSourceCard.statusMsg = i18n.tr("Found %1 .gguf file(s). Tap Download:").arg(customSourceCard.hfFiles.length)
                                    } else {
                                        customSourceCard.hfFiles = []
                                        customSourceCard.statusMsg = (res && res.error) ? res.error : i18n.tr("Lookup failed")
                                    }
                                })
                            }
                        }
                    }
                }

                Label {
                    visible: customSourceCard.statusMsg !== ""
                    text: customSourceCard.statusMsg
                    color: root.secondaryTextColor
                    fontSize: "x-small"
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }

                ListView {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    spacing: units.gu(0.8)
                    model: customSourceCard.hfFiles
                    delegate: Rectangle {
                        width: ListView.view ? ListView.view.width : 0
                        height: units.gu(5.5)
                        color: root.isDark ? "#1A1A1A" : "#F8FAFC"
                        border.color: root.cardBorderColor
                        border.width: 1
                        radius: units.gu(1)

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: units.gu(1.2)
                            anchors.rightMargin: units.gu(1.2)
                            spacing: units.gu(1)

                            Label {
                                text: modelData.filename
                                color: root.primaryTextColor
                                fontSize: "small"
                                elide: Text.ElideMiddle
                                Layout.fillWidth: true
                            }

                            Button {
                                text: i18n.tr("Download")
                                color: root.themeColor
                                onClicked: {
                                    python.call("backend.download_model", [modelData.filename, modelData.url, "hf-" + Date.now()], function() {
                                        customSourceCard.statusMsg = i18n.tr("Downloading %1...").arg(modelData.filename)
                                    })
                                }
                            }
                        }
                    }
                }
            }
        }

        // TAB 0: Search Bar Card
        Rectangle {
            id: searchBarCard
            visible: downloadPage.activeSourceTab === 0
            Layout.fillWidth: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.preferredHeight: units.gu(6.5)
            color: root.cardColor
            border.color: root.cardBorderColor
            border.width: 1
            radius: units.gu(1.5)

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: units.gu(1.5)
                anchors.rightMargin: units.gu(1.5)
                spacing: units.gu(1.5)

                Icon {
                    name: "search"
                    width: units.gu(2.2)
                    height: units.gu(2.2)
                    color: root.tertiaryTextColor
                }

                TextField {
                    id: searchInput
                    Layout.fillWidth: true
                    placeholderText: i18n.tr("Search models...")
                    hasClearButton: true
                    
                    onTextChanged: {
                        downloadPage.populateModelsFromCatalog()
                    }
                }
            }
        }

        // Filter & Sort Chips (Catalog tab)
        Flickable {
            visible: downloadPage.activeSourceTab === 0
            Layout.fillWidth: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.preferredHeight: units.gu(4.2)
            contentWidth: filterChipsRow.implicitWidth
            flickableDirection: Flickable.HorizontalFlick
            clip: true

            Row {
                id: filterChipsRow
                spacing: units.gu(0.8)
                height: parent.height

                Repeater {
                    model: [
                        { key: "all", label: i18n.tr("All") },
                        { key: "downloaded", label: i18n.tr("Downloaded") },
                        { key: "recommended", label: i18n.tr("Recommended") },
                        { key: "lightweight", label: i18n.tr("< 1 GB") }
                    ]
                    delegate: Rectangle {
                        height: units.gu(3.6)
                        width: chipLabel.implicitWidth + units.gu(2.4)
                        radius: units.gu(1.8)
                        anchors.verticalCenter: parent.verticalCenter
                        color: downloadPage.activeFilter === modelData.key ? root.themeColor : root.cardColor
                        border.color: downloadPage.activeFilter === modelData.key ? root.themeColor : root.cardBorderColor
                        border.width: 1

                        Label {
                            id: chipLabel
                            anchors.centerIn: parent
                            text: modelData.label
                            fontSize: "x-small"
                            font.bold: downloadPage.activeFilter === modelData.key
                            color: downloadPage.activeFilter === modelData.key ? "white" : root.bodyTextColor
                        }

                        MouseArea {
                            anchors.fill: parent
                            onClicked: {
                                downloadPage.activeFilter = modelData.key
                                downloadPage.populateModelsFromCatalog()
                            }
                        }
                    }
                }

                Rectangle {
                    height: units.gu(3.6)
                    width: sortChipLabel.implicitWidth + units.gu(2.4)
                    radius: units.gu(1.8)
                    anchors.verticalCenter: parent.verticalCenter
                    color: downloadPage.sortOrder !== "default" ? root.themeBgLight : root.cardColor
                    border.color: downloadPage.sortOrder !== "default" ? root.themeColor : root.cardBorderColor
                    border.width: 1

                    Label {
                        id: sortChipLabel
                        anchors.centerIn: parent
                        text: {
                            if (downloadPage.sortOrder === "smallest") return i18n.tr("Sort: Smallest")
                            if (downloadPage.sortOrder === "name") return i18n.tr("Sort: Name")
                            return i18n.tr("Sort: Default")
                        }
                        fontSize: "x-small"
                        font.bold: downloadPage.sortOrder !== "default"
                        color: downloadPage.sortOrder !== "default" ? root.themeTextColor : root.bodyTextColor
                    }

                    MouseArea {
                        anchors.fill: parent
                        onClicked: {
                            if (downloadPage.sortOrder === "default") {
                                downloadPage.sortOrder = "smallest"
                            } else if (downloadPage.sortOrder === "smallest") {
                                downloadPage.sortOrder = "name"
                            } else {
                                downloadPage.sortOrder = "default"
                            }
                            downloadPage.populateModelsFromCatalog()
                        }
                    }
                }
            }
        }

        StyledListView {
            id: modelsListView
            visible: downloadPage.activeSourceTab === 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.leftMargin: units.gu(1.5)
            Layout.rightMargin: units.gu(1.5)
            Layout.bottomMargin: units.gu(1.5)
            expandToContent: false
            model: modelsList

            delegate: ListItem {
                id: modelListItem
                width: parent ? parent.width : modelsListView.width
                implicitHeight: cardLayout.implicitHeight + units.gu(4.0)
                highlightColor: "transparent"
                divider.visible: index < modelsList.count - 1

                leadingActions: model.ready ? deleteActions : null
                trailingActions: model.ready ? deleteActions : null

                ListItemActions {
                    id: deleteActions
                    actions: [
                        Action {
                            iconName: "delete"
                            text: i18n.tr("Delete")
                            onTriggered: downloadPage.deleteModel(index)
                        }
                    ]
                }

                RowLayout {
                    id: cardLayout
                    x: units.gu(1.5)
                    y: units.gu(2.0)
                    width: parent.width - units.gu(3.0)
                    spacing: units.gu(1.5)

                    // Text & Status Info Column
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: units.gu(0.5)

                        RowLayout {
                            spacing: units.gu(1)
                            Layout.fillWidth: true

                            Label {
                                text: model.name
                                font.bold: true
                                color: root.primaryTextColor
                                Layout.alignment: Qt.AlignVCenter
                                Layout.fillWidth: true
                                elide: Text.ElideRight
                            }

                            // Compatibility Badge Pill
                            Rectangle {
                                implicitWidth: statusRow.implicitWidth + units.gu(2.0)
                                implicitHeight: statusRow.implicitHeight + units.gu(0.8)
                                radius: units.gu(1)
                                color: {
                                    if (model.compatibility === "green") return root.isDark ? "#162E21" : "#E6F4EA"
                                    if (model.compatibility === "yellow") return root.isDark ? "#2D2810" : "#FEF7E0"
                                    return root.isDark ? "#2C1617" : "#FCE8E6"
                                }
                                border.color: {
                                    if (model.compatibility === "green") return root.isDark ? "#214E34" : "#CEEAD6"
                                    if (model.compatibility === "yellow") return root.isDark ? "#4C4119" : "#FEEFC3"
                                    return root.isDark ? "#4D1B1E" : "#FAD2CF"
                                }
                                border.width: units.dp(1)
                                Layout.alignment: Qt.AlignVCenter

                                RowLayout {
                                    id: statusRow
                                    anchors.centerIn: parent
                                    spacing: units.gu(0.6)

                                    Rectangle {
                                        width: units.gu(0.7)
                                        height: units.gu(0.7)
                                        radius: width / 2
                                        color: {
                                            if (model.compatibility === "green") return root.isDark ? "#2ECC71" : "#137333"
                                            if (model.compatibility === "yellow") return root.isDark ? "#F1C40F" : "#B06000"
                                            return root.isDark ? "#E74C3C" : "#C5221F"
                                        }
                                        Layout.alignment: Qt.AlignVCenter
                                    }

                                    Label {
                                        id: compatibilityLabel
                                        text: model.compatibilityText
                                        font.bold: true
                                        fontSize: "xx-small"
                                        color: {
                                            if (model.compatibility === "green") return root.isDark ? "#2ECC71" : "#137333"
                                            if (model.compatibility === "yellow") return root.isDark ? "#F1C40F" : "#B06000"
                                            return root.isDark ? "#E74C3C" : "#C5221F"
                                        }
                                        Layout.alignment: Qt.AlignVCenter
                                    }
                                }
                            }
                        }

                        Label {
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            text: model.size + " - " + model.description
                            color: root.secondaryTextColor
                            fontSize: "small"
                        }

                        ProgressBar {
                            Layout.fillWidth: true
                            minimumValue: 0
                            maximumValue: 1
                            value: model.progress
                            visible: model.downloading || model.paused
                        }

                        Label {
                            text: {
                                if (model.paused) {
                                    return i18n.tr("Paused: ") + Math.round(model.progress * 100) + "%"
                                }
                                if (model.progress === 0.0) {
                                    return i18n.tr("Connecting...")
                                }
                                return i18n.tr("Downloading: ") + Math.round(model.progress * 100) + "%"
                            }
                            visible: model.downloading || model.paused
                            color: root.bodyTextColor
                            fontSize: "small"
                        }
                    }

                    // Trailing Action/State Indicator Icon
                    Icon {
                        name: {
                            if (model.ready) return "ok"
                            if (model.downloading) return "media-playback-pause"
                            if (model.paused) return "media-playback-start"
                            return "next"
                        }
                        width: units.gu(2.2)
                        height: units.gu(2.2)
                        color: model.ready ? "#2ECC71" : (model.downloading ? root.themeTextColor : root.tertiaryTextColor)
                        Layout.alignment: Qt.AlignVCenter

                        SequentialAnimation on opacity {
                            running: model.downloading
                            loops: Animation.Infinite
                            PropertyAnimation { to: 0.4; duration: 800; easing.type: Easing.InOutQuad }
                            PropertyAnimation { to: 1.0; duration: 800; easing.type: Easing.InOutQuad }
                        }

                        MouseArea {
                            anchors.fill: parent
                            onClicked: {
                                if (model.ready) {
                                    // Already ready
                                } else if (model.downloading) {
                                    downloadPage.pauseDownload(index)
                                } else if (model.paused) {
                                    downloadPage.resumeDownload(index)
                                } else {
                                    downloadPage.startDownload(index)
                                }
                            }
                        }
                    }

                    Icon {
                        name: "delete"
                        visible: model.ready
                        width: units.gu(2.2)
                        height: units.gu(2.2)
                        color: "#C7162B"
                        Layout.alignment: Qt.AlignVCenter

                        MouseArea {
                            anchors.fill: parent
                            anchors.margins: -units.gu(0.6)
                            onClicked: downloadPage.deleteModel(index)
                        }
                    }
                }
            }
        }
    }

    Loader {
        id: pickerLoader
        anchors.fill: parent
        onStatusChanged: {
            if (status === Loader.Error) {
                if (source.toString().indexOf("LomiriFilePicker.qml") >= 0) {
                    console.log("Failed to load Lomiri picker, trying Desktop picker...")
                    source = "../components/DesktopFilePicker.qml"
                } else {
                    console.log("Failed to load Desktop picker as well.")
                }
            }
        }
        
        onLoaded: {
            if (item) {
                if (item.hasOwnProperty("title")) {
                    item.title = i18n.tr("Select GGUF Model File")
                }
                if (item.hasOwnProperty("nameFilters")) {
                    item.nameFilters = [
                        "GGUF files (*.gguf)",
                        "All files (*)"
                    ]
                }
                item.fileSelected.connect(function(fileUrl) {
                    downloadPage.importModel(fileUrl)
                })
            }
        }
    }

    // Import Progress Overlay
    Rectangle {
        id: importOverlay
        anchors.fill: parent
        color: Qt.rgba(0, 0, 0, 0.5)
        visible: false
        z: 1000

        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onClicked: {}
        }

        Rectangle {
            anchors.centerIn: parent
            width: parent.width - units.gu(8)
            height: units.gu(18)
            color: root.cardColor
            radius: units.gu(1.5)
            border.color: root.cardBorderColor
            border.width: 1

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: units.gu(2)
                spacing: units.gu(1.5)

                Label {
                    text: i18n.tr("Importing Model...")
                    font.bold: true
                    fontSize: "large"
                    color: root.primaryTextColor
                    Layout.alignment: Qt.AlignHCenter
                }

                Label {
                    id: importFilenameLabel
                    text: ""
                    fontSize: "small"
                    color: root.secondaryTextColor
                    Layout.alignment: Qt.AlignHCenter
                    elide: Text.ElideMiddle
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                }

                ProgressBar {
                    id: importProgressBar
                    Layout.fillWidth: true
                    minimumValue: 0
                    maximumValue: 100
                    value: 0
                }

                Label {
                    id: importProgressLabel
                    text: "0%"
                    color: root.bodyTextColor
                    Layout.alignment: Qt.AlignHCenter
                }
            }
        }
    }


}
