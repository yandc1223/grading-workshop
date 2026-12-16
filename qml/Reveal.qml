import QtQuick
Transition {
    property bool closing: false
    id: effect
    ParallelAnimation {
        NumberAnimation { property: 'opacity'; from: effect.closing ? 1 : 0; to: effect.closing ? 0 : 1; duration: ui.motion * .64; easing.type: Easing.OutQuad }
        NumberAnimation { property: 'scale'; from: effect.closing ? 1 : .954; to: effect.closing ? .976 : 1; duration: ui.motion * (effect.closing ? .64 : 1); easing.type: Easing.OutCubic }
    }
}
