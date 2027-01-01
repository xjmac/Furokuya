import QtQuick

Image {
    id: image
    property string icon: "search"
    property int iconSize: 20
    property string ink: theme.textPrimary

    source: icon === "" ? "" : "image://furokuya/" + icon + "/" + iconSize + "/" + ink.replace("#", "")
    sourceSize.width: iconSize
    sourceSize.height: iconSize
    width: iconSize
    height: iconSize
    fillMode: Image.PreserveAspectFit
    smooth: true
}
