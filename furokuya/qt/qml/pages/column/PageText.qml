import QtQuick

// Broken into lines and shortened before it gets here. The text of others is never read as markup.
Text {
    property bool bold: false

    color: theme.textPrimary
    textFormat: Text.PlainText
    wrapMode: Text.NoWrap
    font.family: theme.fontFamily
    font.weight: bold ? 700 : 500
}
