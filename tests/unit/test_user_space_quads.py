import fitz
import pytest

from pdf_service.core.annotation import get_suggestion_annotations
from pdf_service.generated.redactr.pdf.v1 import pdf_service_pb2 as pb2
from pdf_service.grpc.servicer import PdfServiceServicer

TEXT = "Annual competency review"
PAGE_HEIGHT = 842


def _make_pdf(mutate=None) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=PAGE_HEIGHT)
    page.insert_text((72, 100), TEXT, fontsize=11)
    if mutate:
        mutate(doc, page)
    data = doc.tobytes()
    doc.close()
    return data


def _call(pdf: bytes, user_space: bool = True):
    request = pb2.GetSuggestionAnnotationsRequest(
        pdf_data=pdf,
        suggestions=[pb2.SuggestionInput(text=TEXT)],
        user_space=user_space,
    )
    response = PdfServiceServicer().GetSuggestionAnnotations(request, None)
    assert len(response.annotations) == 1
    return response.annotations[0]


def _corners(quad):
    return [(p.x, p.y) for p in (quad.p1, quad.p2, quad.p3, quad.p4)]


def assert_quads_equal(a, b, abs_tol=0.5):
    for (ax, ay), (bx, by) in zip(_corners(a), _corners(b), strict=True):
        assert ax == pytest.approx(bx, abs=abs_tol)
        assert ay == pytest.approx(by, abs=abs_tol)


def test_plain_page_quad_is_flipped_vertically():
    annotation = _call(_make_pdf())
    quad = annotation.user_space_quad

    assert quad.p1.x == pytest.approx(annotation.x0, abs=0.5)
    assert quad.p1.y == pytest.approx(PAGE_HEIGHT - annotation.y0, abs=0.5)
    assert quad.p4.x == pytest.approx(annotation.x1, abs=0.5)
    assert quad.p4.y == pytest.approx(PAGE_HEIGHT - annotation.y1, abs=0.5)
    assert quad.p2.x == pytest.approx(quad.p4.x, abs=0.5)
    assert quad.p2.y == pytest.approx(quad.p1.y, abs=0.5)
    assert quad.p3.x == pytest.approx(quad.p1.x, abs=0.5)
    assert quad.p3.y == pytest.approx(quad.p4.y, abs=0.5)
    assert quad.p1.y > quad.p3.y
    assert quad.p1.x < quad.p2.x


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_quad_is_unchanged_by_page_rotation(rotation):
    plain = _call(_make_pdf()).user_space_quad
    rotated = _call(_make_pdf(lambda _d, p: p.set_rotation(rotation)))

    assert_quads_equal(rotated.user_space_quad, plain)


def test_quad_is_unchanged_by_crop_box():
    plain = _call(_make_pdf()).user_space_quad
    cropped = _call(_make_pdf(lambda _d, p: p.set_cropbox(fitz.Rect(50, 50, 500, 700))))

    assert_quads_equal(cropped.user_space_quad, plain)


def test_quad_is_unchanged_by_rotation_and_crop_box_together():
    def mutate(_doc, page):
        page.set_cropbox(fitz.Rect(50, 50, 500, 700))
        page.set_rotation(90)

    plain = _call(_make_pdf()).user_space_quad
    both = _call(_make_pdf(mutate))

    assert_quads_equal(both.user_space_quad, plain)


@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("cropped", [False, True])
def test_quad_is_unchanged_by_non_zero_media_box_origin(rotation, cropped):
    # Same user-space text position as the plain page: MediaBox is only
    # extended below and left of the original [0 0 595 842], and the origin
    # of the page content stays put.
    def mutate(doc, page):
        doc.xref_set_key(page.xref, "MediaBox", "[-100 -200 700 900]")
        if cropped:
            doc.xref_set_key(page.xref, "CropBox", "[-50 -100 600 850]")
        doc.xref_set_key(page.xref, "Rotate", str(rotation))

    plain = _call(_make_pdf()).user_space_quad
    shifted = _call(_make_pdf(mutate))

    assert_quads_equal(shifted.user_space_quad, plain)


def test_user_space_quad_absent_by_default():
    annotation = _call(_make_pdf(), user_space=False)

    assert not annotation.HasField("user_space_quad")


def test_core_omits_quad_unless_requested():
    result = get_suggestion_annotations(_make_pdf(), [{"text": TEXT}])

    assert "user_space_quad" not in result["annotations"][0]
