"""Ground visual grading in the student's marks and the requested geometry."""
import base64
import io
import re
from asyncio import to_thread

import cv2
import numpy as np
from PIL import Image

from . import bubble, card_alignment
from .llm import _extract_json


_DRAW_ACTION = re.compile(r"(?:画出|绘出|绘制|作出|补画|补绘|标绘|描绘|画上|在图[^\n。；]{0,20}标出|绘图|作图|涂绘)")
_EARTH_MOTION = re.compile(r"晨昏|昼夜半球|太阳(?:直射|高度|光线|视运动)|日(?:出|落|影|晷)|地球(?:自转|公转|运动)|地轴|极昼|极夜|节气|二分二至|回归线|昼弧|夜弧")


def uses_diagram(project, question):
    kind = question.question_type or project.question_type
    if kind in {bubble.QUESTION_TYPE, "选择题"}:
        return False
    return (question.drawing_required or kind == "画图题"
            or (project.subject == "地理"
                and bool(_DRAW_ACTION.search(question.prompt) and _EARTH_MOTION.search(question.prompt))))


def evidence_instructions(project, question):
    general = (
        "【图形作答核对】图片 A 是印刷底图（若提供），图片 B 才是学生作答。"
        "先读 B 上的图例、坐标和印刷线，和 A 比较，只报告 B 新增且保留的作答。"
        "先确定图上方位与观察视角，再从 B 逐一读取线的起止、箭头尖端、点与标注的关联、"
        "虚线、填涂的哪一侧和曲线端点/峰值。位置用带方向的相对关系或坐标描述。"
        "线条淡时继续检查，跟底图重合时检查是否能看到额外笔迹，不能用标准答案补出笔迹。"
        "区分：明确未画、画错、图被裁切或笔迹无法辨认。前两种按规则计分；后一种影响给分时标记复核。"
    )
    if project.subject != "地理" or not _EARTH_MOTION.search("\n".join((question.prompt,question.rubric))):
        return general
    return general + (
        "【地球运动作图】仅用与本题相关的检查项。先确认北极或南极俯视、侧视、矩形投影、"
        "太阳视运动的地平圈或图表轴，再读 N/S/E/W 与经纬度递增方向；不要把纸面左、右直接当作西、东。"
        "晨昏线与昼夜阴影分别核对，沿当地自转方向判晨昏；特殊纬线的相切应看题设日期和投影。"
        "太阳光箭头指向受光面，杆影指离光源；自转、公转的方向用箭头尖端判断。"
        "曲线核对坐标单位、交点、峰谷、相对位置和时制；地平方位和高度角分开。"
        "允许评分规则认可的画法和近似误差，不因示意图比例、笔迹粗细或图面美观增减分。"
    )


def image_part(data, mime):
    return {"type":"image_url", "image_url":{"url":f"data:image/{mime};base64," + base64.b64encode(data).decode("ascii")}}


def picture_parts(png, originals):
    parts = []
    for i, original in enumerate(originals, 1):
        parts.extend([{"type":"text", "text":f"图片 A{i}（教师导入的原题示意或印刷底图，不计入作答）"},image_part(original,"jpeg")])
    parts.extend([{"type":"text", "text":"图片 B（学生实际作答。仅此图可作为评分证据）"},image_part(png,"png")])
    return parts


def _features(gray):
    keys, descriptors = cv2.SIFT_create(nfeatures=1100).detectAndCompute(gray, None)
    return card_alignment.Features(np.float32([key.pt for key in keys]), descriptors, gray.shape[1], gray.shape[0])


def _long_strokes(marked):
    """Describe a few measurable strokes in image coordinates for visual cross-checks."""
    height,width = marked.shape
    min_length=int(.18*min(width,height))
    lines=cv2.HoughLinesP(np.uint8(marked)*255,1,np.pi/180,35,minLineLength=min_length,maxLineGap=8)
    if lines is None:
        return ""
    selected=[]
    for a,b,c,d in sorted(lines.reshape(-1,4),key=lambda line: -np.linalg.norm(line[:2]-line[2:])):
        vector=(int(c-a),int(d-b))
        if any(abs((a+c)/2-x)<13 and abs((b+d)/2-y)<13 for x,y,_ in selected):
            continue
        label = ("近竖直" if abs(vector[0])<abs(vector[1])*.12 else
                 "近水平" if abs(vector[1])<abs(vector[0])*.12 else "斜线")
        coords=f"({a/width:.2f},{b/height:.2f}) 到 ({c/width:.2f},{d/height:.2f})"
        selected.append(((a+c)/2,(b+d)/2,label+coords))
        if len(selected)==5:
            break
    if len(selected)>=5:
        return ""  # Several dense strokes usually include hatching or text underlines.
    return "、".join(line for _,_,line in selected)


def ink_preview(png, original):
    """Highlight extra dark marks only when the printed artwork can be aligned."""
    source = cv2.imdecode(np.frombuffer(original,np.uint8),cv2.IMREAD_GRAYSCALE)
    answer = cv2.imdecode(np.frombuffer(png,np.uint8),cv2.IMREAD_GRAYSCALE)
    if source is None or answer is None or min(*source.shape,*answer.shape) < 130:
        return None
    height,width = answer.shape
    if max(width,height) > 1400:
        factor=1400/max(width,height)
        width,height = round(width*factor),round(height*factor)
        answer=cv2.resize(answer,(width,height),interpolation=cv2.INTER_AREA)
    original_ratio = source.shape[1]/source.shape[0]
    if abs((width/height)/original_ratio - 1) > .22:
        return None
    source=cv2.resize(source,(width,height),interpolation=cv2.INTER_AREA)
    kernel=np.ones((3,3),dtype=np.uint8)
    visible=cv2.dilate(np.uint8(answer<185),kernel)>0

    def matching_print(gray):
        dark = gray < 155
        if dark.mean() < .004:
            return False
        quadrants = [tile.mean() >= .002 for horizontal in np.array_split(dark,2,axis=0)
                     for tile in np.array_split(horizontal,2,axis=1)]
        return sum(quadrants)>=3 and visible[dark].mean()>=.86

    if not matching_print(source):
        matrix=card_alignment.homography(_features(source),_features(answer),min_inliers=28,min_coverage=.17,min_ratio=.58)
        if matrix is None:
            return None
        corners=np.float32([[[0,0],[width,0],[width,height],[0,height]]])
        projected=cv2.perspectiveTransform(corners,matrix)[0]
        if not np.isfinite(projected).all() or np.max(np.abs((projected-corners[0])/[width,height]))>.11:
            return None
        source=cv2.warpPerspective(source,matrix,(width,height),borderValue=255)
        if not matching_print(source):
            return None
    overlap=cv2.dilate(np.uint8(source<199),kernel)>0
    marked=~overlap & (answer<195) & (source.astype(np.int16)-answer>43)
    marked[:4]=marked[-4:]=False
    marked[:,:4]=marked[:,-4:]=False
    if marked.mean() > .18 or marked.sum() < 22:
        return None
    _, components, stats, _=cv2.connectedComponentsWithStats(np.uint8(marked),8)
    valid=(stats[:,cv2.CC_STAT_AREA]>=7)
    valid[0]=False
    marked=valid[components]
    if marked.sum()<22:
        return None
    original_color=cv2.imdecode(np.frombuffer(png,np.uint8),cv2.IMREAD_COLOR)
    output=cv2.cvtColor(cv2.resize(original_color,(width,height),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2RGB)
    output[marked & (np.ptp(output,axis=2)<24)]=(130,19,106)
    with io.BytesIO() as buffer:
        Image.fromarray(output).save(buffer,format="PNG")
        return buffer.getvalue(),_long_strokes(marked)


async def read_score(client, png, originals, project, question, system, prompt, model_options, *, highlight=False):
    task = prompt + "\n" + evidence_instructions(project,question) + (
        "\n给分前逐项对照：该项规则要求什么、B中看到什么、证据是否足以得分。"
        "优先保留各小题实际所画和得分，不复述解题过程。"
        "原图缺失时仅凭可识别的图例、题干和卷面判分；不足以确定分数时填 needs_review:true。"
        "确认底图完整、看不到新增笔迹才可填 blank。"
        "需要人工复核时写出不确定的线条或标注位置，不用模板化评语。"
    )
    preview = None
    if highlight and len(originals)==1:
        try:
            preview = await to_thread(ink_preview,png,originals[0])
        except cv2.error:
            pass
    if preview is not None:
        highlighted, strokes = preview
        task += ("\nB 保留作答原图的笔迹，紫色标出局部比印刷底图更深的候选，"
                 "可能包含误标，也可能漏过重合笔迹。结合图例检查线条与中线的相对位置。")
        if strokes:
            task += (f"可辅助核对的长笔迹：{strokes}。坐标归一化为 0–1，左上角为原点。"
                     "这里只描述位置与走向，箭头尖端和笔迹用途仍根据图像判断。")
        pictures = picture_parts(highlighted, originals)
    else:
        pictures = picture_parts(png, originals)
    result = _extract_json(await client.chat([{"role":"system","content":system},
                                              {"role":"user","content":[{"type":"text","text":task},*pictures]}], **model_options))
    if preview is not None and result.get("answer_status") == "blank":
        result["needs_review"] = True
        result["comment"] = "底图对比发现疑似笔迹，请核对该处是否属于学生作答。"
    return result
