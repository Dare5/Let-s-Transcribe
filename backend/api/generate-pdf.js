const PDFDocument = require('pdfkit');
const path = require('path');

const FONTS = {
  zh: path.join(process.cwd(), 'fonts', 'NotoSansCJKsc-Regular.otf'),
  ja: path.join(process.cwd(), 'fonts', 'NotoSansCJKjp-Regular.otf'),
  ko: path.join(process.cwd(), 'fonts', 'NotoSansCJKkr-Regular.otf'),
};

const SUPABASE_URL = process.env.SUPABASE_URL;
const SUPABASE_SERVICE_ROLE_KEY = process.env.SUPABASE_SERVICE_ROLE_KEY;
const INTERNAL_API_SECRET = process.env.INTERNAL_API_SECRET;

function formatTimestamp(seconds) {
  const total = Math.floor(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

function buildPdfBuffer(videoTitle, language, sentences) {
  return new Promise((resolve, reject) => {
    const doc = new PDFDocument({ margin: 50 });
    const chunks = [];
    doc.on('data', (chunk) => chunks.push(chunk));
    doc.on('end', () => resolve(Buffer.concat(chunks)));
    doc.on('error', reject);

    const textWidth = 500;
    const font = FONTS[language];

    doc.font('Helvetica').fontSize(18).text(videoTitle || "Let's Transcribe", { align: 'center' });
    doc.moveDown(2);

    for (const sentence of sentences) {
      if (doc.y > doc.page.height - doc.page.margins.bottom - 110) {
        doc.addPage();
      }

      doc.font(font).fontSize(16).text(sentence.original, { width: textWidth });
      if (sentence.romanization) {
        doc.font(font).fontSize(11).fillColor('#555').text(sentence.romanization, { width: textWidth });
      }
      doc.font('Helvetica').fontSize(12).fillColor('#000').text(sentence.translation, { width: textWidth });
      doc.font('Helvetica').fontSize(9).fillColor('#888').text(formatTimestamp(sentence.start), { width: textWidth });
      doc.fillColor('#000');
      doc.moveDown(1.5);
    }

    doc.end();
  });
}

module.exports = async (req, res) => {
  if (req.headers['x-internal-secret'] !== INTERNAL_API_SECRET) {
    res.status(401).json({ error: 'unauthorized' });
    return;
  }

  const { job_id, user_id, language, video_title, sentences } = req.body || {};

  if (!job_id || !user_id || !language || !Array.isArray(sentences)) {
    res.status(400).json({ error: 'missing job_id, user_id, language, or sentences' });
    return;
  }
  if (!FONTS[language]) {
    res.status(400).json({ error: `unsupported language '${language}'` });
    return;
  }

  try {
    const pdfBuffer = await buildPdfBuffer(video_title, language, sentences);
    const objectName = `${user_id}/${job_id}.pdf`;

    const uploadResp = await fetch(
      `${SUPABASE_URL}/storage/v1/object/pdfs/${encodeURIComponent(objectName)}`,
      {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${SUPABASE_SERVICE_ROLE_KEY}`,
          apikey: SUPABASE_SERVICE_ROLE_KEY,
          'Content-Type': 'application/pdf',
        },
        body: pdfBuffer,
      }
    );

    if (!uploadResp.ok) {
      const text = await uploadResp.text();
      throw new Error(`Supabase upload failed (${uploadResp.status}): ${text}`);
    }

    res.status(200).json({ pdf_storage_path: objectName });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
};
