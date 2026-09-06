const PDFDocument = require('pdfkit');
const path = require('path');

const FONTS = {
  zh: path.join(process.cwd(), 'fonts', 'NotoSansCJKsc-Regular.otf'),
  ja: path.join(process.cwd(), 'fonts', 'NotoSansCJKjp-Regular.otf'),
  ko: path.join(process.cwd(), 'fonts', 'NotoSansCJKkr-Regular.otf'),
};

const SENTENCES = [
  {
    lang: 'zh',
    original: '今天天气很好,我们决定去公园散步',
    romanization: 'Jīntiān tiānqì hěn hǎo, wǒmen juédìng qù gōngyuán sànbù',
    translation: 'The weather is nice today, so we decided to go for a walk in the park.',
    timestamp: '00:01:23',
  },
  {
    lang: 'ja',
    original: '今日はいい天気なので、公園に散歩に行きました',
    romanization: 'Kyō wa ii tenki na node, kōen ni sanpo ni ikimashita',
    translation: 'Since the weather is nice today, I went for a walk in the park.',
    timestamp: '00:02:10',
  },
  {
    lang: 'ko',
    original: '오늘 날씨가 좋아서 공원에 산책하러 갔어요',
    romanization: 'Oneul nalssiga joh-aseo gongwon-e sanchaekhareo gasseoyo',
    translation: 'Since the weather was nice today, I went for a walk in the park.',
    timestamp: '00:03:45',
  },
];

module.exports = (req, res) => {
  const doc = new PDFDocument({ margin: 50 });

  res.setHeader('Content-Type', 'application/pdf');
  res.setHeader('Content-Disposition', 'inline; filename="spike-pdf-test.pdf"');
  doc.pipe(res);

  doc.font('Helvetica').fontSize(18).text("Let's Transcribe — PDF spike test", { align: 'center' });
  doc.moveDown(2);

  const textWidth = 320;

  for (const sentence of SENTENCES) {
    doc.font(FONTS[sentence.lang]).fontSize(16).text(sentence.original, { width: textWidth });
    doc.font(FONTS[sentence.lang]).fontSize(11).fillColor('#555').text(sentence.romanization, { width: textWidth });
    doc.font('Helvetica').fontSize(12).fillColor('#000').text(sentence.translation, { width: textWidth });
    doc.font('Helvetica').fontSize(9).fillColor('#888').text(sentence.timestamp, { width: textWidth });
    doc.fillColor('#000');
    doc.moveDown(1.5);
  }

  doc.end();
};
