import QtQuick
import QtQuick.Controls.Basic
import "../controls"

// Under the header, and only while the field is focused or still holds text.
Item {
    id: row
    height: host.shell.searchShown ? theme.minTouch + 8 : 0
    visible: host.shell.searchShown

    Rectangle {
        id: field
        x: host.shell.margin
        width: parent.width - 2 * host.shell.margin - theme.minTouch - 8
        height: theme.minTouch
        radius: theme.radius
        color: theme.elevation2

        FIcon {
            x: 12
            anchors.verticalCenter: parent.verticalCenter
            icon: "search"
            iconSize: 20
        }

        Text {
            id: hint
            objectName: "searchHint"
            x: 40
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - 48
            text: "Search titles"
            color: theme.textMuted
            font.family: theme.fontFamily
            font.pixelSize: theme.fontBody
            font.weight: 500
            visible: searchField.text === ""
            textFormat: Text.PlainText
            enabled: false
        }

        TextField {
            id: searchField
            objectName: "searchField"
            x: 36
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - 44
            height: parent.height - 8
            color: theme.textPrimary
            font.family: theme.fontFamily
            font.pixelSize: theme.fontBody
            font.weight: 500
            selectByMouse: true
            placeholderText: ""
            background: Item {}
            leftPadding: 4
            rightPadding: 4
            topPadding: 0
            bottomPadding: 0

            Keys.onEscapePressed: function (event) {
                host.shell.endSearch()
                event.accepted = true
            }
            Keys.onReturnPressed: function (event) {
                host.shell.submitSearch()
                event.accepted = true
            }
            Keys.onEnterPressed: function (event) {
                host.shell.submitSearch()
                event.accepted = true
            }
            onTextChanged: host.shell.setSearchText(text)
            onActiveFocusChanged: host.shell.setSearchFocused(activeFocus)
        }
        MouseArea {
            anchors.fill: parent
            z: 2
            propagateComposedEvents: true
            onPressed: function (mouse) {
                host.shell.pressSearch()
                mouse.accepted = false
            }
            onPositionChanged: function (mouse) { mouse.accepted = false }
            onReleased: function (mouse) { mouse.accepted = false }
            onDoubleClicked: function (mouse) { mouse.accepted = false }
            onPressAndHold: function (mouse) { mouse.accepted = false }
        }
        Rectangle {
            anchors.fill: parent
            anchors.margins: -theme.focusWidth
            radius: theme.radius + theme.focusWidth
            color: "transparent"
            border.width: host.input.showsRing && host.input.focusItem === "searchField" ? theme.focusWidth : 0
            border.color: theme.focus
            enabled: false
        }
    }

    BareButton {
        objectName: "btnCloseSearch"
        x: field.x + field.width + 8
        iconName: "close"
        width: theme.minTouch
        focusPolicy: Qt.NoFocus
        onClicked: host.shell.endSearch()
        Accessible.name: "Close search"
    }

    Connections {
        target: host.shell
        function onSearchFocus() {
            searchField.forceActiveFocus()
        }
        function onChanged() {
            if (searchField.text !== host.shell.searchText)
                searchField.text = host.shell.searchText
        }
    }
}
