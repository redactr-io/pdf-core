from __future__ import annotations

from typing import TYPE_CHECKING

import grpc
import pymupdf

from pdf_service.core import (
    annotation,
    document_info,
    redaction,
    risky_annotations,
    text_extraction,
    verification,
)
from pdf_service.generated.redactr.pdf.v1 import pdf_service_pb2 as pb2
from pdf_service.generated.redactr.pdf.v1 import pdf_service_pb2_grpc as pb2_grpc

if TYPE_CHECKING:
    from pdf_service.core.types import (
        PointResult,
        QuadResult,
        RedactionLogEntryResult,
        RedactionStyleConfig,
        SuggestionInputItem,
    )


def _to_pb_quad(quad: QuadResult) -> pb2.Quad:
    def point(p: PointResult) -> pb2.Point:
        return pb2.Point(x=p["x"], y=p["y"])

    return pb2.Quad(
        p1=point(quad["p1"]),
        p2=point(quad["p2"]),
        p3=point(quad["p3"]),
        p4=point(quad["p4"]),
    )


class PdfServiceServicer(pb2_grpc.PdfServiceServicer):
    def GetDocumentInfo(self, request, context):
        try:
            result = document_info.get_document_info(request.pdf_data)
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            return
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")
            return

        meta = result["metadata"]
        pages = [
            pb2.PageInfo(
                page_number=p["page_number"],
                has_text=p["has_text"],
                has_images=p["has_images"],
                likely_scanned=p["likely_scanned"],
                width=p["width"],
                height=p["height"],
            )
            for p in result["pages"]
        ]

        return pb2.DocumentInfoResponse(
            page_count=result["page_count"],
            file_size_bytes=result["file_size_bytes"],
            is_encrypted=result["is_encrypted"],
            has_text_content=result["has_text_content"],
            has_annotations=result["has_annotations"],
            existing_annotation_count=result["existing_annotation_count"],
            metadata=pb2.DocumentMetadata(
                title=meta["title"],
                author=meta["author"],
                producer=meta["producer"],
                creator=meta["creator"],
            ),
            pages=pages,
        )

    def ExtractText(self, request, context):
        pages = list(request.pages) if request.pages else None
        ocr_options = None
        if request.HasField("ocr"):
            ocr_options = {
                "enabled": request.ocr.enabled,
                "language": request.ocr.language or "eng",
                "force": request.ocr.force,
            }

        try:
            for page_result in text_extraction.extract_text(
                request.pdf_data,
                pages,
                request.include_word_positions,
                ocr_options,
            ):
                blocks = [
                    pb2.TextBlock(
                        text=b["text"],
                        x0=b["x0"],
                        y0=b["y0"],
                        x1=b["x1"],
                        y1=b["y1"],
                        block_number=b["block_number"],
                        line_number=b["line_number"],
                    )
                    for b in page_result["blocks"]
                ]
                yield pb2.PageTextResponse(
                    page_number=page_result["page_number"],
                    text=page_result["text"],
                    blocks=blocks,
                )
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")

    def GetSuggestionAnnotations(self, request, context):
        suggestion_inputs: list[SuggestionInputItem] = [
            {
                "text": s.text,
                # proto3 optional: HasField returns False when unset.
                "page_number": s.page_number if s.HasField("page_number") else None,
                "reason": s.reason,
                "confidence": s.confidence,
                "explanation": s.explanation,
                "recommendation": s.recommendation,
            }
            for s in request.suggestions
        ]

        try:
            result = annotation.get_suggestion_annotations(
                request.pdf_data, suggestion_inputs, user_space=request.user_space
            )
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            return
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")
            return

        annotations = [
            pb2.Annotation(
                user_space_quad=_to_pb_quad(a["user_space_quad"])
                if "user_space_quad" in a
                else None,
                annotation_id=a["annotation_id"],
                page=a["page"],
                text=a["text"],
                x0=a["x0"],
                y0=a["y0"],
                x1=a["x1"],
                y1=a["y1"],
                reason=a["reason"],
                confidence=a["confidence"],
                explanation=a["explanation"],
                recommendation=a["recommendation"],
            )
            for a in result["annotations"]
        ]

        return pb2.GetSuggestionAnnotationsResponse(
            xfdf=result["xfdf"],
            total_annotations=result["total_annotations"],
            annotations=annotations,
        )

    def ApplyRedactions(self, request, context):
        style_config: RedactionStyleConfig | None = None
        if request.HasField("style"):
            s = request.style
            sc: RedactionStyleConfig = {}
            if s.fill_color:
                sc["fill_color"] = s.fill_color
            if s.border_color:
                sc["border_color"] = s.border_color
            if s.text_color:
                sc["text_color"] = s.text_color
            if s.icon_png:
                sc["icon_png"] = s.icon_png
            if s.label_prefix:
                sc["label_prefix"] = s.label_prefix
            style_config = sc

        try:
            result = redaction.apply_redactions(
                request.pdf_data, request.xfdf, style_config=style_config
            )
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            return
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")
            return

        log_entries = [
            pb2.RedactionLogEntry(
                redaction_id=entry["redaction_id"],
                page=entry["page"],
                x0=entry["x0"],
                y0=entry["y0"],
                x1=entry["x1"],
                y1=entry["y1"],
            )
            for entry in result["redaction_log"]
        ]

        return pb2.ApplyRedactionsResponse(
            pdf_data=result["pdf_data"],
            redactions_applied=result["redactions_applied"],
            content_hash=result["content_hash"],
            redaction_log=log_entries,
        )

    def VerifyRedactions(self, request, context):
        log: list[RedactionLogEntryResult] = [
            {
                "redaction_id": e.redaction_id,
                "page": e.page,
                "x0": e.x0,
                "y0": e.y0,
                "x1": e.x1,
                "y1": e.y1,
            }
            for e in request.redaction_log
        ]

        try:
            result = verification.verify_redactions(request.pdf_data, log)
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            return
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")
            return

        entries = [
            pb2.RedactionVerification(
                redaction_id=e["redaction_id"],
                page=e["page"],
                passed=e["passed"],
                residual_text=e["residual_text"],
                has_residual_images=e["has_residual_images"],
            )
            for e in result["entries"]
        ]

        return pb2.VerifyRedactionsResponse(
            all_passed=result["all_passed"],
            entries=entries,
        )

    def DetectRiskyAnnotations(self, request, context):
        try:
            result = risky_annotations.detect_risky_annotations(request.pdf_data)
        except ValueError as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))
            return
        except Exception as e:
            context.abort(grpc.StatusCode.INTERNAL, f"Processing failed: {e}")
            return

        findings = [
            pb2.RiskyAnnotation(
                annotation_id=f["annotation_id"],
                page=f["page"],
                x0=f["x0"],
                y0=f["y0"],
                x1=f["x1"],
                y1=f["y1"],
                source_subtype=f["source_subtype"],
                has_residual_text=f["has_residual_text"],
                has_residual_images=f["has_residual_images"],
            )
            for f in result["findings"]
        ]

        return pb2.DetectRiskyAnnotationsResponse(
            findings=findings,
            total_findings=result["total_findings"],
        )

    def MergePdfs(self, request, context):
        """Merge multiple PDFs into a single document, preserving page order."""
        if len(request.pdfs) == 0:
            raise ValueError("at least one PDF required")

        output = pymupdf.open()
        try:
            for pdf_bytes in request.pdfs:
                with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src:
                    output.insert_pdf(src)

            merged_bytes = output.tobytes()
            page_count = len(output)
        finally:
            output.close()

        return pb2.MergePdfsResponse(
            pdf_data=merged_bytes,
            page_count=page_count,
        )
