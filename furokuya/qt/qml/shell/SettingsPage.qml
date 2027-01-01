import QtQuick
import "../pages/column"

// Covers the header and the page. The notices, the progress and the hints stay in sight.
Item {
    id: page
    objectName: "settingsPage"
    visible: host.pages.settingsOpen
    clip: true
    onHeightChanged: host.pages.noteSettings(height)
    Component.onCompleted: host.pages.noteSettings(height)

    Loader {
        id: loader
        anchors.fill: parent
        active: host.pages.settingsView !== null
        sourceComponent: ColumnPage { view: host.pages.settingsView }
    }

    Connections {
        target: host.pages
        function onFocusWhere(zone) {
            if (zone === "SETTINGS" && loader.item)
                loader.item.forceActiveFocus()
        }
    }
}
