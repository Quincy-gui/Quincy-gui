"""Compare PDFs exported by the same Word installation. Never extract report text."""
import argparse
from contextlib import closing
import json
from math import hypot
from pathlib import Path
import re

import pypdfium2 as pdf


def _metrics(page):
    """Collect geometry only. Form XObjects have their own coordinate systems."""
    x0, y0, _, _ = page.get_bbox()
    images, text = [], []
    for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE, pdf.raw.FPDF_PAGEOBJ_TEXT]):
        matrix = obj.get_matrix()
        parent = obj.container
        while parent is not None:
            matrix = matrix.multiply(parent.get_matrix())
            parent = parent.container
        if isinstance(obj, pdf.PdfImage):
            l, b, r, t = matrix.on_rect(0, 0, 1, 1)
            images.append([round(v, 2) for v in (l-x0, b-y0, r-x0, t-y0)])
        else:
            name = re.sub(r"^[A-Z]{6}\+", "", obj.get_font().get_base_name())
            size = round(obj.get_font_size() * hypot(matrix.c, matrix.d), 2)
            text.append((matrix.f-y0, matrix.e-x0, (name, size)))

    # Words on a common baseline may be split into many font runs. Compare
    # the line's left edge, baseline and font set, independent of word lengths.
    lines = []
    for y, x, font in sorted(text, reverse=True):
        if not lines or lines[-1][1] - y > 0.5:
            lines.append([x, y, {font}])
        else:
            lines[-1][0] = min(lines[-1][0], x)
            lines[-1][2].add(font)
    info = dict(sizePt=[round(v, 2) for v in page.get_size()], rotation=page.get_rotation(),
                fonts=sorted({font for _, _, font in text}), lineCount=len(lines),
                imagesPt=sorted(images, key=lambda box: (-box[3], box[0])))
    return info, lines


def _moved(left, right):
    return any(abs(a-b) > 0.5 for a, b in zip(left, right))


def _check(page, reference, generated):
    a, old = _metrics(reference)
    b, new = _metrics(generated)
    reasons = []
    if _moved(a["sizePt"], b["sizePt"]) or a["rotation"] != b["rotation"]:
        reasons.append("页面尺寸或方向变化")
    if a["fonts"] != b["fonts"]:
        reasons.append("字体或字号变化")
    if not old or not new:
        reasons.append("存在无文字对象的页面，无法检验字体与文字行")
    if len(old) != len(new):
        reasons.append("文字行数变化")
    elif old:
        if any(_moved(l[:2], r[:2]) for l, r in zip(old, new)):
            reasons.append("文字行起点或基线位置变化")
        if a["fonts"] == b["fonts"] and any(l[2] != r[2] for l, r in zip(old, new)):
            reasons.append("各行所用字体或字号变化")
    if len(a["imagesPt"]) != len(b["imagesPt"]):
        reasons.append("图片数量变化")
    elif any(_moved(l, r) for l, r in zip(a["imagesPt"], b["imagesPt"])):
        reasons.append("图片位置或尺寸变化")
    return dict(page=page, reasons=reasons, reference=a, generated=b)


def compare(reference, generated):
    """Return one-based review pages. A clear result is not a pixel equality test."""
    differences = []
    with pdf.PdfDocument(reference) as source, pdf.PdfDocument(generated) as result:
        na, nb = len(source), len(result)
        if min(na, nb) < 1 or max(na, nb) > 2000:
            raise ValueError("请分别提供不超过 2000 页的非空 PDF。")
        for i in range(max(na, nb)):
            if i >= min(na, nb):
                reason = "输出多出页面" if i >= na else "输出缺少页面"
                differences.append(dict(page=i+1, reasons=[reason]))
                continue
            try:
                with closing(source[i]) as a, closing(result[i]) as b:
                    item = _check(i+1, a, b)
                    if item["reasons"]:
                        differences.append(item)
            except pdf.PdfiumError:
                differences.append(dict(page=i+1, reasons=["页面对象无法解析，请人工核对"]))
    return dict(referencePages=na, generatedPages=nb,
                manualPages=[d["page"] for d in differences], differences=differences,
                scope="按页序对照，长度单位为 pt，位置和尺寸容差 0.5 pt。图片坐标为左、下、右、上。"
                      "按基线近似分行，同一高度的多列可能合并。未核验正文、图像内容、矢量图和逐像素一致性。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐页比较同一 Word 环境另存的参考 PDF 和输出 PDF。")
    parser.add_argument("reference", type=Path)
    parser.add_argument("generated", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="对照结果 JSON")
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".json" or args.out.resolve() in (args.reference.resolve(), args.generated.resolve()):
        parser.error("请将结果写入独立的 JSON 文件。")
    try:
        result = compare(args.reference, args.generated)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except (pdf.PdfiumError, OSError, ValueError):
        parser.error("对照失败，请检查 PDF 是否完整且未加密，并确认输出目录可写。")
    pages = result["manualPages"]
    print(f"参考 {result['referencePages']} 页，输出 {result['generatedPages']} 页，需人工核对 {len(pages)} 页。")
    if pages:
        print("需核对页号为 " + "、".join(map(str, pages)))
    print(result["scope"])


if __name__ == "__main__":
    main()
