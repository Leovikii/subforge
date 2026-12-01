export const timingOptions = ['自动 · 内嵌字幕优先', '保留字幕原时间'];

const dialogue = [
  ['旅はまだ終わっていない。', 'The journey has yet to end.', '旅途還沒有結束。', '旅途还没结束。'],
  ['明日の朝、ここを出よう。', 'Let us leave tomorrow morning.', '明天早上離開這裡吧。', '明早我们就出发吧。'],
  ['忘れ物はない？', 'Have you left anything behind?', '有沒有落下東西？', '东西都带齐了吗？'],
];

export function stem(name) {
  return name.replace(/\.[^.]+$/, '');
}

export function episodeCode(name) {
  const match = stem(name).match(/(?:^|[ ._-])s(\d{1,3})[ ._-]*e(\d{1,4})(?:$|[ ._-])/i);
  return match ? Number(match[1]) + ':' + Number(match[2]) : '';
}

export function episodeName(name) {
  const [season, episode] = episodeCode(name).split(':');
  return episode ? `S${season.padStart(2, '0')}E${episode.padStart(2, '0')}` : '单集';
}

export function makeProject(cards) {
  return {id: '', cards, title: '', language: '', manualAssociation: null, timing: timingOptions[0],
    stage: 'materials', episode: '', cue: 0, episodes: [], queueDue: 0, updated: 0, deliveries: {}};
}

export function makeEpisodes(cards, language) {
  const rolesByEpisode = new Map();
  for (const card of cards.filter(card => card.enabled && card.id !== 'video')) {
    for (const file of card.files) {
      const name = episodeName(file.name);
      if (!rolesByEpisode.has(name)) rolesByEpisode.set(name, new Set());
      rolesByEpisode.get(name).add(card.id);
    }
  }
  return [...rolesByEpisode].sort(([left], [right]) => left.localeCompare(right, undefined, {numeric: true}))
    .map(([name, roles]) => {
      const hasOriginal = roles.has('original');
      const hasChinese = roles.has('chinese');
      const proofreadOnly = hasChinese && roles.size === 1;
      return {name, hasOriginal, hasChinese, chineseOnly: false,
        cues: dialogue.map(([japanese, english, initial, proposed], index) => {
          const current = hasChinese ? initial : '';
          const suggestion = proofreadOnly ? [proposed, null, ''][index] : proposed;
          return {id: index + 1, start: `00:00:0${3 * index + 1}.000`, end: `00:00:0${3 * index + 3}.000`,
            original: hasOriginal ? (language === '英语' ? english : japanese) : '',
            current, suggestion, choice: 'suggestion', text: suggestion ?? current, confirmed: false};
        })};
    });
}

function suggestedText(cue) {
  return cue.suggestion === null ? cue.current : cue.suggestion;
}

export function reviewChoice(cue) {
  if (cue.choice) return cue.choice;
  // Backups and browser drafts from the first preview only stored the adopted text.
  if (cue.text === suggestedText(cue)) return 'suggestion';
  if (cue.current && cue.text === cue.current) return 'keep';
  return 'manual';
}

export function reviewText(cue) {
  const choice = reviewChoice(cue);
  const text = choice === 'suggestion' ? suggestedText(cue)
    : choice === 'keep' ? cue.current : cue.manualText ?? cue.text;
  return (text || '').trim();
}

export function reviewStatus(cue) {
  if (cue.blockingReason || !reviewText(cue)) return 'blocked';
  return cue.confirmed ? 'confirmed' : 'pending';
}

export function reviewed(episode) {
  return Boolean(episode?.cues.length && episode.cues.every(cue => reviewStatus(cue) === 'confirmed'));
}

export function deliverable(project) {
  return project.queueDue ? [] : project.episodes.filter(episode =>
    reviewed(episode) && (episode.hasOriginal || episode.chineseOnly));
}

export function allowedStage(project, stage) {
  if (stage === 'export' && deliverable(project).length) return 'export';
  if (stage !== 'materials' && project.episodes.length) return 'review';
  return 'materials';
}

const utf8 = new TextEncoder();

// Stored ZIP entries keep the preview self-contained and preserve subtitle bytes.
export function zipFiles(files) {
  const local = [];
  const directory = [];
  let offset = 0;
  let directorySize = 0;
  for (const {name, content} of files) {
    const filename = utf8.encode(name);
    const bytes = utf8.encode(content);
    let crc = -1;
    for (const byte of bytes) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    }
    const localHeader = new DataView(new ArrayBuffer(30));
    localHeader.setUint32(0, 0x04034b50, true);
    localHeader.setUint16(4, 20, true);
    localHeader.setUint16(6, 0x0800, true);
    localHeader.setUint16(12, 33, true);
    localHeader.setUint32(14, ~crc, true);
    localHeader.setUint32(18, bytes.length, true);
    localHeader.setUint32(22, bytes.length, true);
    localHeader.setUint16(26, filename.length, true);
    local.push(localHeader, filename, bytes);

    const entry = new DataView(new ArrayBuffer(46));
    entry.setUint32(0, 0x02014b50, true);
    entry.setUint16(4, 20, true);
    new Uint8Array(entry.buffer).set(new Uint8Array(localHeader.buffer, 4, 26), 6);
    entry.setUint32(42, offset, true);
    directory.push(entry, filename);
    offset += 30 + filename.length + bytes.length;
    directorySize += 46 + filename.length;
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, directorySize, true);
  end.setUint32(16, offset, true);
  return new Blob([...local, ...directory, end], {type: 'application/zip'});
}
