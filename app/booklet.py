"""Read ruled answer-book pages with a separate two-row question-number grid."""
from statistics import median

import cv2
import numpy as np


def find_numbered_page(mask, panels):
    height, width = mask.shape
    results = []
    headers = [box for box in panels if .40 <= box[2]-box[0] <= .58
               and .075 <= box[3]-box[1] <= .13 and box[1] <= .23 and box[0] < .24]
    for header in headers:
        left, top, right, bottom = header
        x0, y0 = round(left*width), round(top*height)
        crop = mask[y0:round(bottom*height), x0:round(right*width)]
        number = marked_number(crop)
        if number is None:
            continue
        bounds = ruled_area(mask, panels, header)
        if bounds and all(number != n or abs(y-bounds[1]) >= .02 for n, y, _ in results):
            results.append((number, bounds[1], bounds))
    return (results[0][0], results[0][2]) if len(results) == 1 else None


def marked_number(crop):
    height, width = crop.shape
    cells = []
    for contour in cv2.findContours(crop, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (.032*width <= w <= .053*width and .77*w <= h <= 1.23*w
                and cv2.contourArea(contour) >= .56*w*h):
            continue
        center = (x+w/2, y+h/2, w, h)
        if not any(abs(center[0]-a) < .25*w and abs(center[1]-b) < .25*h for a,b,_,_ in cells):
            cells.append(center)
    rows = []
    for cell in sorted(cells, key=lambda cell: cell[1]):
        if not rows or cell[1] - rows[-1][0][1] > .12*height:
            rows.append([])
        rows[-1].append(cell)
    rows = [sorted(row) for row in rows if 10 <= len(row) <= 13]
    if len(rows) != 2:
        return None
    top, bottom = rows
    dy = median(y for _,y,_,_ in bottom) - median(y for _,y,_,_ in top)
    if not .19*height <= dy <= .29*height:
        return None
    pitch = median(right[0]-left[0] for row in rows for left,right in zip(row,row[1:]))
    if not .064*width <= pitch <= .083*width:
        return None
    # The first square is close to the header's left edge. If a cross breaks a
    # square's outline, the other row and unmarked cells recover its position.
    starts = [x - round((x-.054*width)/pitch)*pitch for row in rows for x,_,_,_ in row]
    start = median(starts)
    if not .031*width <= start <= .081*width:
        return None
    marks = []
    for offset, row, length in ((1, top, 12), (13, bottom, 13)):
        indexes = [round((x-start)/pitch) for x,_,_,_ in row]
        if (len(indexes) != len(set(indexes)) or min(indexes) < 0 or max(indexes) >= length
                or any(abs(x-start-i*pitch) > .17*pitch for i,(x,_,_,_) in zip(indexes,row))):
            return None
        # Interpolate the small page skew so edge cells keep their true centers.
        first, last = row[0], row[-1]
        slope = (last[1]-first[1]) / (last[0]-first[0])
        half = .34*min(median(w for _,_,w,_ in row), median(h for _,_,_,h in row))
        for pos in range(length):
            x = start + pos*pitch
            y = first[1] + (x-first[0])*slope
            interior = crop[round(y-half):round(y+half),round(x-half):round(x+half)]
            marks.append((float((interior > 0).mean()), offset+pos))
    marks.sort(reverse=True)
    strength, number = marks[0]
    # The last cell is printed as ≥25, which does not identify a single number.
    return number if number < 25 and strength >= .075 and strength-marks[1][0] >= .055 else None


def ruled_area(mask, panels, header):
    height, width = mask.shape
    left, _, _, bottom = header
    boxes = [box for box in panels if abs(box[0]-left) <= .032 and -.004 <= box[1]-bottom <= .035
             and .64 <= box[2]-box[0] <= .94 and .48 <= box[3]-box[1] <= .79]
    if boxes:
        return max(boxes, key=lambda box: (box[2]-box[0])*(box[3]-box[1]))
    # Ink may touch a side and prevent the outer contour from closing. The two
    # long side rules are still measurable independently.
    y0 = round((bottom-.018)*height)
    segments = cv2.HoughLinesP(mask[y0:], 1, np.pi/720, 75, minLineLength=round(.43*height),
                              maxLineGap=round(.07*height))
    if segments is None:
        return None
    sides = []
    for x1,y1,x2,y2 in segments.reshape(-1,4):
        x = (x1+x2)/(2*width)
        start,end = (min(y1,y2)+y0)/height,(max(y1,y2)+y0)/height
        if abs(x1-x2) <= .018*width and -.021 <= start-bottom <= .045 and .46 <= end-start <= .79:
            sides.append((x,start,end))
    pairs = [(a,b) for a in sides for b in sides if abs(a[0]-left) <= .035 and .64 <= b[0]-a[0] <= .94
             and -.004 <= b[1]-bottom <= .031 and a[1] <= b[1]+.024 and a[2] >= b[1]+.62*(b[2]-b[1])]
    if not pairs:
        return None
    a,b = max(pairs, key=lambda pair: min(s[2]-s[1] for s in pair))
    end = last_writing_line(mask[:, round(a[0]*width):round(b[0]*width)], b[1])
    return (float(a[0]), float(b[1]), float(b[0]), end) if end is not None else None


def last_writing_line(mask, top):
    height, width = mask.shape
    start = max(0, round((top-.004)*height))
    end = min(height, round((top+.72)*height))
    crop = mask[start:end]
    aligned = cv2.dilate(crop, np.ones((7,1), np.uint8))
    joined = cv2.morphologyEx(aligned, cv2.MORPH_CLOSE, np.ones((1,round(width*.022)), np.uint8))
    rules = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((1,round(width*.42)), np.uint8))
    coverage = (rules > 0).mean(axis=1)
    hits = np.flatnonzero(coverage >= .66)
    lines = [(group[0] + group[-1])/2 for group in np.split(hits,np.flatnonzero(np.diff(hits) > .009*height)+1)
             if len(group)]
    if len(lines) < 14:
        return None
    gaps = [gap for gap in np.diff(lines) if gap >= .017*height]
    if not gaps:
        return None
    period = median(gaps)
    if not .021*height <= period <= .044*height:
        return None
    # Recognize the run of regular ruled lines and exclude footer text.
    typical = [line for line in lines if any(.84*period <= abs(line-other) <= 1.16*period for other in lines)]
    if not typical:
        return None
    bottom = (start+typical[-1])/height
    if not .64 <= bottom-top <= .71:
        return None
    return float(bottom)
