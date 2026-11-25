import io
import fitz


# Keep each text chunk well below spaCy's default nlp.max_length (1,000,000 chars).
MAX_CHUNK_CHARS = 100_000


class FileManager:
    """
    Extracts text content from uploaded files.
    """

    # =================================================================
    # GLOBAL FUNCTIONS
    # =================================================================

    def extract_texts_from_pdf(self, uploaded_file) -> list[str]:
        """
        Returns the text of the uploaded file as a list of chunks
        (one per page for paged documents).
        """
        uploaded_file.seek(0)
        file_bytes = uploaded_file.read()
        extension = uploaded_file.name.rsplit(".", 1)[-1].lower() if "." in uploaded_file.name else ""

        if extension in {"txt", "md"}:
            return self._chunk_text(file_bytes.decode("utf-8", errors="ignore"))

        if extension in {"csv", "xls", "xlsx", "ods"}:
            return self._chunk_text(self._sheet_file_to_text(file_bytes, extension))

        # PDF, EPUB, images and other formats supported by PyMuPDF.
        try:
            with fitz.open(stream=file_bytes, filetype=extension or None) as doc:
                texts = [page.get_text() for page in doc]
        except Exception as exc:
            raise ValueError(
                "File type not supported. Supported formats: PDF, EPUB, TXT, MD, CSV, XLS, XLSX, ODS."
            ) from exc

        if not any(text.strip() for text in texts):
            raise ValueError("File appears empty or text extraction failed.")

        return texts

    # =================================================================
    # LOCAL FUNCTIONS
    # =================================================================

    def _sheet_file_to_text(self, file_bytes: bytes, extension: str) -> str:
        """
        Converts sheet files to delimited plain text.
        """
        import pandas as pd

        if extension == "csv":
            df = pd.read_csv(io.BytesIO(file_bytes))
        elif extension in {"xls", "xlsx", "ods"}:
            df = pd.read_excel(io.BytesIO(file_bytes))
        else:
            raise ValueError("Unsupported sheet extension.")

        return df.to_csv(index=False)


    def _chunk_text(self, text: str) -> list[str]:
        """
        Splits text into chunks on line boundaries so that no chunk exceeds MAX_CHUNK_CHARS.
        """
        chunks = []
        current = []
        current_len = 0

        for line in text.splitlines(keepends=True):
            # Hard-split pathologically long lines (flush first to keep order).
            if len(line) > MAX_CHUNK_CHARS and current:
                chunks.append("".join(current))
                current, current_len = [], 0
            while len(line) > MAX_CHUNK_CHARS:
                split_at = line.rfind(" ", 0, MAX_CHUNK_CHARS)
                if split_at <= 0:
                    split_at = MAX_CHUNK_CHARS
                chunks.append(line[:split_at])
                line = line[split_at:]

            if current_len + len(line) > MAX_CHUNK_CHARS and current:
                chunks.append("".join(current))
                current, current_len = [], 0

            current.append(line)
            current_len += len(line)

        if current:
            chunks.append("".join(current))

        return chunks or [""]
