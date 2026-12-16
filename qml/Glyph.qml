import QtQuick
Canvas {
    property string glyph
    property color ink: ui.muted
    implicitWidth: 20; implicitHeight: 20
    onInkChanged: requestPaint()
    onGlyphChanged: requestPaint()
    onPaint: {
        const c = getContext('2d')
        c.reset(); c.scale(width/24,height/24); c.lineWidth=1.85; c.strokeStyle=ink; c.lineJoin='round'; c.lineCap='round'
        function line(points) {
            c.beginPath(); c.moveTo(points[0],points[1]); for(let i=2;i<points.length;i+=2)c.lineTo(points[i],points[i+1]); c.stroke()
        }
        function box(x,y,w,h) { c.beginPath(); c.roundedRect(x,y,w,h,2,2); c.stroke() }
        function circle(x,y,r) { c.beginPath(); c.arc(x,y,r,0,Math.PI*2); c.stroke() }
        switch(glyph) {
        case 'online': box(2,4,20,14); line([8,21,16,21]); line([12,18,12,21]); line([8,11,11,14,16,8]); break
        case 'local': box(5,2,14,20); line([9,7,15,7]); line([9,11,13,11]); line([9,16,11,18,15,14]); break
        case 'report': line([3,3,3,21,22,21]); line([8,16,8,11]); line([13,16,13,5]); line([18,16,18,8]); break
        case 'settings': line([3,7,6,7]); circle(9,7,3); line([12,7,21,7]); line([3,17,12,17]); circle(15,17,3); line([18,17,21,17]); break
        case 'moon': c.beginPath(); c.moveTo(9,3); c.bezierCurveTo(-3,8,5,27,18,19); c.lineTo(21,16); c.bezierCurveTo(12,18,6,11,9,3); c.stroke(); break
        case 'sun': circle(12,12,4); for(let j=0;j<8;j++){let a=j*Math.PI/4;line([12+7*Math.cos(a),12+7*Math.sin(a),12+10*Math.cos(a),12+10*Math.sin(a)])} break
        case 'compact': box(2,4,20,16); line([15,4,15,20]); line([6,12,11,12]); line([9,9,12,12,9,15]); break
        case 'expand': line([3,10,3,4,9,4]);line([15,4,21,4,21,10]);line([21,14,21,20,15,20]);line([9,20,3,20,3,14]);break
        case 'motion': line([3,8,9,8]);line([1,12,6,12]);line([3,16,9,16]);line([13,5,21,12,13,19]);break
        }
    }
}
