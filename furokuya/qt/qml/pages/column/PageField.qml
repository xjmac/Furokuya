import QtQuick
import QtQuick.Controls.Basic

// A line to type in. The page keeps what is typed, letter by letter.
Item {
    id: root
    required property var view
    required property var row
    readonly property bool typing: view.typingKey === row.key

    Rectangle {
        anchors.fill: parent
        anchors.margins: 5
        radius: 6
        color: root.row.can ? theme.elevation2 : theme.elevation1
        border.width: root.view.focusKey === root.row.key ? 3 : 0
        border.color: theme.focus
    }

    TextField {
        id: field
        objectName: root.row.key + "Input"
        anchors.fill: parent
        anchors.margins: 5
        leftPadding: 12
        rightPadding: 12
        enabled: root.row.can
        activeFocusOnTab: false
        focusPolicy: Qt.ClickFocus
        echoMode: root.row.secret ? TextInput.Password : TextInput.Normal
        inputMethodHints: Qt.ImhNoAutoUppercase | Qt.ImhNoPredictiveText | (root.row.secret ? Qt.ImhSensitiveData : 0)
        color: enabled ? theme.textPrimary : theme.textDisabled
        selectionColor: theme.primary
        selectedTextColor: theme.onPrimary
        font.family: theme.fontFamily
        font.pixelSize: root.row.size
        font.weight: 500
        selectByMouse: true
        verticalAlignment: TextInput.AlignVCenter
        background: null
        Accessible.name: root.row.label ? root.row.label : root.row.hint
        onTextEdited: root.view.typed(root.row.key, text)
        onActiveFocusChanged: {
            if (activeFocus)
                root.view.typingBegan(root.row.key)
        }
        Component.onCompleted: text = root.view.fieldText(root.row.key)
    }

    PageText {
        anchors.left: parent.left
        anchors.leftMargin: 17
        anchors.verticalCenter: parent.verticalCenter
        visible: field.text === "" && field.preeditText === ""
        text: root.row.hint
        color: theme.textMuted
        font.pixelSize: root.row.size
    }

    Connections {
        target: root.view
        function onFieldSet(key) {
            if (key === root.row.key)
                field.text = root.view.fieldText(key)
        }
    }

    onTypingChanged: follow()
    Component.onCompleted: follow()

    // The page takes the cursor back when typing ends.
    function follow() {
        if (typing)
            field.forceActiveFocus()
    }
}
