import QtQuick
import "../pages/column"

// The pages that cover the window. Dialogs lie among them, see DialogLayer.
Repeater {
    model: host.dialogs.pageModel
    delegate: Item {
        id: page
        required property bool isTop
        required property int stack
        required property var view

        objectName: page.isTop ? "pageOverlay" : ""
        anchors.fill: parent
        z: 40 + stack

        ColumnPage {
            anchors.fill: parent
            view: page.view
        }
    }
}
