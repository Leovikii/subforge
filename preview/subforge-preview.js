import * as Vue from './vendor/vue.esm-browser.prod.js';
import {allowedStage, deliverable, episodeCode, episodeName, makeEpisodes, makeProject, reviewChoice, reviewed,
  reviewStatus, reviewText, stem, timingOptions, zipFiles} from './workspace.js?v=review-choices';

window.Vue = Vue;
await new Promise((resolve, reject) => {
  const script = document.createElement('script');
  script.src = './vendor/quasar.umd.prod.js';
  script.onload = resolve;
  script.onerror = reject;
  document.head.append(script);
});

const {computed, createApp, reactive, ref, watch} = Vue;
const Quasar = window.Quasar;
const pages = {projects: '字幕工程', review: '新建校对', rename: '批量重命名', settings: '设置'};
const videoTypes = '.mkv,.mp4,.mov,.webm,.avi,.m4v,.ts';
const subtitleTypes = '.srt,.ass';
const video = ['video', '视频', 'movie', videoTypes];
const original = ['original', '原文字幕', 'subtitles', subtitleTypes];
const auxiliary = ['auxiliary', '辅助译本', 'translate', subtitleTypes];
const chinese = ['chinese', '中文译本', 'closed_caption', subtitleTypes];
const subtitle = ['subtitle', '待更名字幕', 'subtitles', subtitleTypes];
const materialSpecs = [video, original, auxiliary, chinese];
const projectsKey = 'subforge.preview.projects.v1';
const settingsKey = 'subforge.preview.settings.v1';
const reviewLabels = {pending: '待确认', blocked: '需处理', confirmed: '已确认'};
const reviewFilters = [{label: '全部', value: 'all'},
  ...Object.entries(reviewLabels).map(([value, label]) => ({label, value}))];
const catalog = [
  {title: '葬送的芙莉莲', language: '日语', provider: 'Bangumi', id: '400602',
    aliases: ['葬送のフリーレン', '葬送的芙莉蓮', 'Frieren', 'Sousou no Frieren']},
  {title: 'Severance', language: '英语', provider: 'IMDb', id: 'tt11280740',
    aliases: ['人生切割术', '人生切割術']}
];

function makeCards(specs) {
  return specs.map(([id, label, icon, accept]) => ({id, label, icon, accept, enabled: false, files: []}));
}

function titleFromFilename(name) {
  const title = stem(name).replace(/^\[[^\]]+\]\s*/, '')
    .split(/(?:^|[ ._-])s\d{1,3}[ ._-]*e\d{1,4}(?=$|[ ._-])|[ ._-](?:19\d{2}|20\d{2})[ ._-](?=\d{3,4}p)|[ ._-](?:\d{3,4}p|Blu-?Ray|WEB[- ]?DL)\b/i)[0]
    .replace(/[ ._-](?:zh(?:-hans|-hant|-cn|-tw)?|chs|cht|ja|jpn|en|eng|ko|kor|source|original|aux|简体|繁體)$/i, '')
    .replace(/[._]+/g, ' ').trim().replace(/[ -]+$/, '');
  return title || stem(name);
}

function matchCatalog(title) {
  const normalized = title.normalize('NFKC')
    .replace(/\s*[-–—]\s*\d{1,3}(?:v\d+)?(?:\s*(?:\[[^\]]*\]|\([^)]*\)))*$/i, '')
    .replace(/\s*[\[(](?:19|20)\d{2}[\])]\s*$/, '').trim().toLowerCase();
  const matches = catalog.filter(entry => [entry.title, ...entry.aliases].some(alias => alias.toLowerCase() === normalized));
  return matches.length === 1 ? matches[0] : null;
}

function mediaUrl({provider, id}) {
  if (provider === 'Bangumi' && /^[1-9]\d*$/.test(id)) return 'https://bgm.tv/subject/' + id;
  if (provider === 'IMDb' && /^tt\d{7,}$/.test(id)) return 'https://www.imdb.com/title/' + id + '/';
  return '';
}

function languageHint(name) {
  const hint = stem(name).match(/(?:^|[ ._-])(jpn|ja|eng|en|kor|ko|chi|zho|fra|fr)(?=$|[ ._-])/i);
  const languages = {jpn: '日语', ja: '日语', eng: '英语', en: '英语', kor: '韩语', ko: '韩语', chi: '中文', zho: '中文', fra: '法语', fr: '法语'};
  return hint ? languages[hint[1].toLowerCase()] : '';
}

const examples = {
  jp: {
    video: ['葬送的芙莉莲.S01E01.jpn.mkv', '葬送的芙莉莲.S01E02.jpn.mkv'],
    original: ['葬送的芙莉莲.S01E01.jpn.ass', '葬送的芙莉莲.S01E02.jpn.ass'],
    chinese: ['葬送的芙莉莲.S01E01.zh-hant.ass', '葬送的芙莉莲.S01E02.zh-hans.ass'],
  },
  en: {
    video: ['Severance.S01E01.eng.mkv', 'Severance.S01E02.eng.mkv'],
    original: ['Severance.S01E01.eng.srt', 'Severance.S01E02.eng.srt'],
    chinese: ['Severance.S01E01.zh-hans.srt', 'Severance.S01E02.zh-hans.srt'],
  },
  zh: {chinese: ['夏目友人帐.S01E01.zh-hant.ass']},
  rename: {
    video: ['葬送的芙莉莲.S01E01.1080p.mkv', '葬送的芙莉莲.S01E02.1080p.mkv'],
    subtitle: ['旧版.S01E01.ass', '旧版.S01E02.srt'],
  },
};

function sampleCards(cards, id) {
  for (const card of cards) {
    const files = examples[id][card.id] || [];
    card.files = files.map(name => ({name, from: id === 'jp' && card.id === 'video' ? '可写媒体目录样例' : '样例'}));
    card.enabled = id === 'rename' || files.length > 0;
  }
}

function suggestedTitle(cards) {
  const file = cards.find(card => card.enabled && card.files.length)?.files[0];
  if (!file) return '';
  const title = titleFromFilename(file.name);
  return matchCatalog(title)?.title || title;
}

function seedProjects() {
  const now = Date.now();
  return [['jp', '日语', 'review'], ['en', '英语', 'export'], ['zh', '日语', 'materials']]
    .map(([id, language, stage], index) => {
      const draft = makeProject(makeCards(materialSpecs));
      sampleCards(draft.cards, id);
      Object.assign(draft, {id: `sample-${id}`, stage, language, updated: now - (index + 1) * 3600000});
      if (stage !== 'materials') {
        draft.episodes = makeEpisodes(draft.cards, language);
        draft.episode = draft.episodes[0].name;
        draft.cue = 1;
        if (stage === 'export') draft.episodes.forEach(episode => episode.cues.forEach(cue => {cue.confirmed = true;}));
        else {
          draft.episodes[0].cues[0].confirmed = true;
          draft.cue = 2;
        }
      }
      return draft;
    });
}

function readStorage(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    return value === null ? fallback() : JSON.parse(value);
  } catch {
    return fallback();
  }
}

createApp({
  setup() {
    const page = ref('projects');
    const menuOpen = ref(false);
    const projects = ref(readStorage(projectsKey, seedProjects));
    const project = ref(makeProject(makeCards(materialSpecs)));
    const search = ref('');
    const backupInput = ref(null);
    const reviewCards = computed(() => project.value.cards);
    const renameCards = reactive(makeCards([['video', '源视频', 'movie', videoTypes], subtitle])
      .map(card => ({...card, enabled: true})));
    const renameAssignments = reactive(new Map());
    const activeCards = computed(() => page.value === 'rename' ? renameCards : reviewCards.value);
    const pageTitle = computed(() => pages[page.value]);
    const dialog = reactive({open: false, type: '', card: null, method: '', remoteKind: 'server',
      server: '', path: '', results: [], provider: '', query: '', candidates: []});
    const toast = ref('');
    let toastTimer;
    const timing = computed({get: () => project.value.timing, set: value => {project.value.timing = value;}});
    const sync = ref(false);
    const reviewStage = computed(() => project.value.stage);
    const reviewEpisodes = computed(() => project.value.episodes);
    const cueId = computed({get: () => project.value.cue, set: value => {project.value.cue = value;}});
    const reviewFilter = ref('all');
    const pending = computed(() => Boolean(project.value.queueDue));
    const readyEpisodes = computed(() => deliverable(project.value));
    const chosenEpisodes = ref([]);
    const destination = ref('browser');
    const conflictFiles = ref([]);
    const deliveryMessage = ref('');
    const settings = reactive({endpoint: '', model: '', apiKey: '', workers: 3, rate: 30, opensubtitles: '',
      bangumi: true, imdb: true, serverName: '', serverAddress: '', protocol: 'SMB', defaultSync: false,
      ...readStorage(settingsKey, () => ({}))});
    sync.value = settings.defaultSync;
    const settingsMessage = ref('');
    const providerOptions = computed(() => [
      ...(settings.bangumi ? ['Bangumi'] : []),
      ...(settings.imdb ? ['IMDb'] : [])
    ]);
    const serverOptions = computed(() => [...new Set([settings.serverName.trim() || '媒体库（样例）', '媒体库（样例）'])]);

    function persist(key, value) {
      try {
        localStorage.setItem(key, JSON.stringify(value));
      } catch {
        notice('浏览器存储不可用，本次修改只能保留在当前页面。');
      }
    }

    watch(projects, value => persist(projectsKey, value), {deep: true});

    function touch() {
      if (project.value.id) project.value.updated = Date.now();
    }

    function ensureDraft() {
      if (project.value.id) return;
      project.value.id = crypto.randomUUID();
      touch();
      projects.value.push(project.value);
      history.replaceState(null, '', '#project/' + project.value.id + '/materials');
      notice('工程草稿已保存');
    }

    function applyRoute() {
      const [route, id, stage] = location.hash.slice(1).split('/');
      if (route === 'new') {
        if (page.value !== 'review' || project.value.id) project.value = makeProject(makeCards(materialSpecs));
        page.value = 'review';
      } else if (route === 'project') {
        const selected = projects.value.find(item => item.id === id);
        if (!selected) {
          history.replaceState(null, '', '#projects');
          page.value = 'projects';
          return;
        }
        const wanted = ['materials', 'review', 'export'].includes(stage) ? stage : selected.stage;
        selected.stage = allowedStage(selected, wanted);
        project.value = selected;
        page.value = 'review';
        if (stage !== selected.stage) history.replaceState(null, '', `#project/${id}/${selected.stage}`);
      } else {
        page.value = route === 'rename' || route === 'settings' ? route : 'projects';
      }
    }

    function navigate(route) {
      location.hash = route;
      applyRoute();
    }

    function goStage(stage) {
      const current = project.value;
      if (current.id && allowedStage(current, stage) === stage) navigate(`project/${current.id}/${stage}`);
    }

    function finishQueued() {
      for (const item of projects.value) {
        if (item.queueDue && item.queueDue <= Date.now()) {
          item.queueDue = 0;
          item.updated = Date.now();
        }
      }
    }

    finishQueued();
    setInterval(finishQueued, 250);
    window.addEventListener('hashchange', applyRoute);
    applyRoute();

    const projectRows = computed(() => projects.value.map(item => {
      const title = item.title || suggestedTitle(item.cards) || '未命名工程';
      const total = new Set(item.cards.flatMap(card => card.enabled ? card.files.map(file => episodeName(file.name)) : [])).size;
      const count = item.queueDue ? 0 : item.episodes.filter(reviewed).length;
      const ready = deliverable(item).length;
      const status = item.queueDue ? ['processing', '处理中'] : ready && ready === total ? ['ready', '可导出']
        : item.episodes.length ? ['reviewing', '审阅中'] : ['draft', '草稿'];
      return {id: item.id, title, status, count, total, updated: item.updated, language: item.language};
    }).filter(item => item.title.toLowerCase().includes((search.value || '').trim().toLowerCase()))
      .sort((left, right) => right.updated - left.updated));
    const dateFormat = new Intl.DateTimeFormat('zh-CN', {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false});
    const formatDate = value => dateFormat.format(value);

    function activeFiles(id, cards = activeCards.value) {
      const card = cards.find(item => item.id === id);
      return card?.enabled ? card.files : [];
    }

    function addFiles(card, names, from) {
      const accepted = new Set(card.accept.split(','));
      let rejected = false;
      let added = false;
      for (const name of names) {
        const extension = name.match(/\.[^.]+$/)?.[0].toLowerCase();
        if (!accepted.has(extension)) {
          rejected = true;
          continue;
        }
        if (card.files.some(file => file.name === name)) continue;
        card.files.push({name, from});
        added = true;
      }
      if (added && page.value === 'review') {
        ensureDraft();
        touch();
      }
      if (rejected) notice('请选择受支持的文件格式');
    }

    function addDropped(card, event) {
      addFiles(card, [...event.dataTransfer.files].map(file => file.name), '拖入');
    }

    function removeFile(card, name) {
      card.files = card.files.filter(file => file.name !== name);
      if (page.value !== 'rename') return;
      if (card.id === 'video') renameAssignments.delete(name);
      else for (const [videoName, subtitleName] of renameAssignments) {
        if (subtitleName === name) renameAssignments.delete(videoName);
      }
    }

    function notice(message) {
      toast.value = message;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => {toast.value = '';}, 2800);
    }

    function saveSettings() {
      const {apiKey, opensubtitles, ...saved} = settings;
      persist(settingsKey, saved);
      sync.value = settings.defaultSync;
      settingsMessage.value = '已保存预览设置';
    }

    const media = computed(() => {
      const videos = activeFiles('video', reviewCards.value);
      const originals = activeFiles('original', reviewCards.value);
      const auxiliaries = activeFiles('auxiliary', reviewCards.value);
      const translations = activeFiles('chinese', reviewCards.value);
      const identityFiles = [videos, originals, auxiliaries, translations].find(files => files.length);
      if (!identityFiles) return {title: '', language: '', provider: ''};
      const first = identityFiles[0];

      const title = titleFromFilename(first.name);
      const known = matchCatalog(title);
      const language = project.value.language || languageHint(videos[0]?.name || '')
        || languageHint(originals[0]?.name || '') || known?.language || '';
      const suggested = language === '日语' ? 'Bangumi' : language ? 'IMDb' : '';
      const provider = providerOptions.value.includes(suggested) ? suggested : '';
      const candidate = known?.provider === provider
        && identityFiles.every(file => matchCatalog(titleFromFilename(file.name))?.id === known.id)
        ? known : null;
      return {title: known?.title || title, language, provider, candidate};
    });
    const association = computed(() => project.value.manualAssociation || media.value.candidate);
    const projectName = computed(() => project.value.title || association.value?.title || media.value.title);

    const reviewMode = computed(() => {
      const hasOriginal = activeFiles('original', reviewCards.value).length > 0;
      const hasChinese = activeFiles('chinese', reviewCards.value).length > 0;
      if (hasOriginal && hasChinese) return '开始双语校对';
      if (hasChinese) return '开始校对';
      if (hasOriginal) return '开始翻译';
      if (activeFiles('auxiliary', reviewCards.value).length) return '开始转译';
      return '';
    });
    const hasReviewVideo = computed(() => activeFiles('video', reviewCards.value).length > 0);
    const hasOriginal = computed(() => activeFiles('original', reviewCards.value).length > 0);
    const reviewInputs = computed(() => {
      const files = new Map();
      for (const card of reviewCards.value.filter(card => card.enabled)) {
        for (const file of card.files) {
          const name = episodeName(file.name);
          if (!files.has(name)) files.set(name, [timing.value, project.value.language]);
          files.get(name).push([card.id, file.name, file.from]);
        }
      }
      return files;
    });
    watch([project, reviewInputs], ([current, inputs], [previous, before]) => {
      if (current !== previous) return;
      touch();
      const remaining = current.episodes.filter(episode =>
        JSON.stringify(inputs.get(episode.name)) === JSON.stringify(before.get(episode.name)));
      if (current.episodes.length === remaining.length) return;
      current.episodes = remaining;
      if (!remaining.length) current.queueDue = 0;
      if (!remaining.some(episode => episode.name === current.episode)) selectEpisode(remaining[0]?.name || '');
      notice('受素材或时间参照影响的片集需重新处理');
    });
    const episodeOverview = computed(() => [...reviewInputs.value.keys()].sort((left, right) =>
      left.localeCompare(right, undefined, {numeric: true})).map(name => {
      const files = reviewCards.value.flatMap(card => (card.enabled ? card.files : [])
        .filter(file => episodeName(file.name) === name).map(file => ({...file, role: card.label})));
      return {name, files, actionable: files.some(file => file.role !== '视频')};
    }));
    const currentEpisode = computed(() => reviewEpisodes.value.find(episode => episode.name === project.value.episode));
    const selectedCue = computed(() => currentEpisode.value?.cues.find(cue => cue.id === cueId.value));
    const reviewCues = computed(() => currentEpisode.value?.cues || []);
    const visibleCues = computed(() => reviewFilter.value === 'all' ? reviewCues.value
      : reviewCues.value.filter(cue => reviewStatus(cue) === reviewFilter.value));
    const confirmableCues = computed(() => reviewCues.value.filter(cue => reviewStatus(cue) === 'pending'));
    const needsAttention = computed(() => reviewCues.value.filter(cue => reviewStatus(cue) === 'blocked').length);
    const reviewedEpisode = computed(() => reviewCues.value.length - confirmableCues.value.length - needsAttention.value);
    const episodeReady = computed(() => reviewed(currentEpisode.value));
    const reviewedTotal = computed(() => reviewEpisodes.value.reduce((count, episode) =>
      count + episode.cues.filter(cue => reviewStatus(cue) === 'confirmed').length, 0));
    const cueTotal = computed(() => reviewEpisodes.value.reduce((count, episode) => count + episode.cues.length, 0));
    const choiceOptions = computed(() => [
      {label: '采用建议', value: 'suggestion'},
      ...(selectedCue.value?.current?.trim() ? [{label: '保留现译', value: 'keep'}] : []),
      {label: '手动修改', value: 'manual'},
    ]);
    watch(currentEpisode, () => {reviewFilter.value = 'all';});

    const subtitleChoices = computed(() => activeFiles('subtitle', renameCards).map(file => file.name));
    const renamePairs = computed(() => {
      const videos = activeFiles('video', renameCards).map(file => file.name);
      const available = new Set(subtitleChoices.value);
      const pairs = new Map();
      for (const name of videos) {
        if (!renameAssignments.has(name)) continue;
        const selected = renameAssignments.get(name);
        if (available.delete(selected)) pairs.set(name, selected);
        else if (!selected) pairs.set(name, '');
      }

      function matchUnique(key) {
        function index(names) {
          const groups = new Map();
          for (const name of names) {
            const value = key(name);
            if (value) groups.set(value, [...(groups.get(value) || []), name]);
          }
          return groups;
        }
        const videoGroups = index(videos.filter(name => !pairs.has(name)));
        const subtitleGroups = index(available);
        for (const [value, candidates] of videoGroups) {
          const matches = subtitleGroups.get(value);
          if (candidates.length !== 1 || matches?.length !== 1) continue;
          pairs.set(candidates[0], matches[0]);
          available.delete(matches[0]);
        }
      }
      matchUnique(name => stem(name).toLowerCase());
      matchUnique(name => stem(name).toLowerCase()
        .replace(/[._ -](source|original|chinese|auxiliary|aux|reference|ref)$/, '')
        .replace(/[._ -](zh(?:[-_](?:hans|hant|cn|tw))?|chs|cht|jpn|ja|eng|en|kor|ko)(?=$|[._ -])/, '')
        .replace(/^[ ._-]+|[ ._-]+$/g, '').replace(/[ ._-]+/g, '-'));
      matchUnique(episodeCode);

      const rows = videos.map(name => {
        const selected = pairs.get(name) || '';
        const extension = selected.match(/\.[^.]+$/)?.[0] || '';
        return {video: name, subtitle: selected, output: selected ? stem(name) + extension : ''};
      });
      const counts = new Map();
      for (const row of rows) {
        const key = row.output.toLowerCase();
        if (key) counts.set(key, (counts.get(key) || 0) + 1);
      }
      return rows.map(row => counts.get(row.output.toLowerCase()) > 1
        ? {...row, output: '', problem: '输出文件名冲突'} : row);
    });
    const unpairedSubtitles = computed(() => {
      const allocated = new Set(renamePairs.value.map(row => row.subtitle));
      return subtitleChoices.value.filter(name => !allocated.has(name));
    });
    const unpairedCount = computed(() => renamePairs.value.filter(row => !row.subtitle).length + unpairedSubtitles.value.length);
    const matchedCount = computed(() => renamePairs.value.filter(row => row.output).length);

    function chooseRenameSubtitle(row, selected) {
      const previous = selected && renamePairs.value.find(pair => pair.subtitle === selected && pair.video !== row.video);
      renameAssignments.set(row.video, selected || '');
      if (previous) renameAssignments.set(previous.video, row.subtitle);
    }

    function pairRenameByOrder() {
      renamePairs.value.forEach((row, index) => renameAssignments.set(row.video, subtitleChoices.value[index] || ''));
    }
    const exampleOptions = computed(() => page.value === 'rename'
      ? [{id: 'rename', label: '两集视频与字幕'}]
      : [
        {id: 'jp', label: '双语校对 · 日语'},
        {id: 'en', label: '双语校对 · 英语'},
        {id: 'zh', label: '仅中文译本 · 繁体'}
      ]);

    function showDialog(type) {
      dialog.type = type;
      dialog.open = true;
    }

    function openExamples() {
      showDialog('examples');
    }

    function loadExample(id) {
      if (id === 'rename') renameAssignments.clear();
      sampleCards(activeCards.value, id);
      if (id !== 'rename') ensureDraft();
      dialog.open = false;
    }

    function openSource(card, method) {
      Object.assign(dialog, {card, method, remoteKind: 'server', server: serverOptions.value[0], path: '', results: []});
      showDialog('source');
    }

    watch(() => dialog.remoteKind, () => {dialog.results = [];});
    const sourceFieldLabel = computed(() => dialog.remoteKind === 'subtitles' ? '作品名称'
      : dialog.method === 'local' ? '本机路径' : '远程路径');
    function findSource() {
      const search = dialog.path.trim();
      const entered = search.split(/[\\/]/).filter(Boolean).at(-1);
      const extension = entered?.match(/\.[^.]+$/)?.[0].toLowerCase();
      if (dialog.remoteKind !== 'subtitles' && extension && dialog.card.accept.split(',').includes(extension)) {
        dialog.results = [entered];
        return;
      }
      const title = dialog.remoteKind === 'subtitles' && search ? search : '葬送的芙莉莲';
      const suffix = {video: 'jpn.mkv', original: 'jpn.ass', auxiliary: 'eng.srt', chinese: 'zh-hant.ass', subtitle: 'srt'}[dialog.card.id];
      dialog.results = ['01', '02'].map(episode => title + '.S01E' + episode + '.' + suffix);
    }

    function useSource(name) {
      const from = dialog.remoteKind === 'subtitles' ? 'OpenSubtitles 样例'
        : dialog.method === 'local' ? '本机路径样例' : '远程样例';
      addFiles(dialog.card, [name], from);
      dialog.open = false;
    }

    function searchMedia() {
      const query = dialog.query.trim().toLowerCase().replace(/^#/, '');
      const identity = {provider: dialog.provider, id: query};
      if (mediaUrl(identity)) {
        const known = catalog.find(entry => entry.provider === identity.provider && entry.id === identity.id);
        dialog.candidates = [known || identity];
        return;
      }
      dialog.candidates = catalog.filter(entry => entry.provider === dialog.provider &&
        [entry.title, entry.id, ...entry.aliases].some(value => value.toLowerCase().includes(query)));
    }

    watch(() => dialog.provider, () => {
      if (dialog.open && dialog.type === 'media') searchMedia();
    });

    function openMedia() {
      const current = association.value;
      const editingCurrent = current && providerOptions.value.includes(current.provider);
      const provider = editingCurrent ? current.provider : media.value.provider || providerOptions.value[0];
      if (!provider) return;
      const query = editingCurrent ? current.id : media.value.title;
      Object.assign(dialog, {provider, query, candidates: []});
      searchMedia();
      showDialog('media');
    }

    function isCurrentMedia(entry) {
      const current = association.value;
      return current?.provider === entry.provider && current.id === entry.id;
    }

    function selectMedia(entry) {
      project.value.manualAssociation = entry;
      touch();
      dialog.open = false;
      notice('已保存关联 · ' + entry.provider + ' ' + entry.id);
    }

    function selectEpisode(name) {
      project.value.episode = name;
      cueId.value = currentEpisode.value?.cues[0]?.id || 0;
    }

    function openReview() {
      if (!reviewMode.value || !project.value.id) return;
      const prior = new Map(reviewEpisodes.value.map(episode => [episode.name, episode]));
      const episodes = makeEpisodes(reviewCards.value, media.value.language);
      if (episodes.some(episode => !prior.has(episode.name))) {
        project.value.episodes = episodes.map(episode => prior.get(episode.name) || episode);
        project.value.queueDue = Date.now() + 2100;
        touch();
      }
      if (!currentEpisode.value) selectEpisode(episodes[0].name);
      goStage('review');
    }

    function updateReviewText(cue, previousText) {
      cue.text = reviewText(cue);
      if (cue.text !== previousText) cue.confirmed = false;
      touch();
    }

    function chooseReview(value) {
      const cue = selectedCue.value;
      if (!cue || reviewChoice(cue) === value || !choiceOptions.value.some(option => option.value === value)) return;
      const previousText = reviewText(cue);
      if (value === 'manual' && cue.manualText === undefined) cue.manualText = previousText;
      cue.choice = value;
      updateReviewText(cue, previousText);
    }

    function editCue(value) {
      const cue = selectedCue.value;
      if (!cue || reviewChoice(cue) !== 'manual') return;
      const previousText = reviewText(cue);
      cue.choice = 'manual';
      cue.manualText = value;
      updateReviewText(cue, previousText);
    }

    function confirmEpisode() {
      const cues = confirmableCues.value;
      if (pending.value || !cues.length) return;
      for (const cue of cues) {
        cue.choice = reviewChoice(cue);
        cue.text = reviewText(cue);
        cue.confirmed = true;
      }
      touch();
      notice(`已确认本集 ${cues.length} 条`);
    }

    function downloadFile(name, content) {
      const blob = content instanceof Blob ? content : new Blob([content], {type: 'text/plain;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function downloadRenameSample() {
      const text = '字幕工坊重命名演示。';
      const files = renamePairs.value.filter(row => row.output).map(({output: name}) => ({name,
        content: /\.ass$/i.test(name)
          ? '[Script Info]\nScriptType: v4.00+\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,' + text + '\n'
          : '1\n00:00:01,000 --> 00:00:03,000\n' + text + '\n'}));
      if (files.length === 1) downloadFile(files[0].name, files[0].content);
      else if (files.length) downloadFile('SubForge-批量重命名.zip', zipFiles(files));
    }

    function chineseContent(episode) {
      const lines = episode.cues.map((cue, index) =>
        [index + 1, cue.start.replace('.', ',') + ' --> ' + cue.end.replace('.', ','), reviewText(cue), ''].join('\r\n'));
      return lines.join('\r\n');
    }

    function bilingualContent(episode) {
      function assText(text) {
        return text.replace(/[\\{}]/g, char => ({'\\':'＼','{':'｛','}':'｝'})[char]).replace(/\r?\n/g, '\\N');
      }
      function assTime(value) {
        return value.replace(/^0/, '').slice(0, -1);
      }
      const ass = [
        '[Script Info]', 'ScriptType: v4.00+', 'PlayResX: 1920', 'PlayResY: 1080', '',
        '[V4+ Styles]',
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding',
        'Style: Chinese,Noto Sans CJK SC,62,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,3,0,2,40,40,130,1',
        'Style: Original,Noto Sans CJK JP,46,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,3,0,2,40,40,68,1',
        '', '[Events]',
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text'
      ];
      for (const cue of episode.cues) {
        const time = assTime(cue.start) + ',' + assTime(cue.end);
        ass.push('Dialogue: 0,' + time + ',Chinese,,0,0,0,,' + assText(reviewText(cue)),
          'Dialogue: 0,' + time + ',Original,,0,0,0,,' + assText(cue.original));
      }
      return ass.concat('').join('\r\n');
    }

    function prepareChinese() {
      if (!episodeReady.value || currentEpisode.value.hasOriginal) return;
      currentEpisode.value.chineseOnly = true;
      touch();
      notice('中文成品样例已就绪');
    }

    function safeName(name) {
      return name.replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_').trim();
    }

    const exportRows = computed(() => readyEpisodes.value.map(episode => {
      const bound = activeFiles('video', reviewCards.value).find(file => episodeName(file.name) === episode.name);
      const name = bound ? stem(bound.name) : [projectName.value, episode.name === '单集' ? '' : episode.name].filter(Boolean).join('.');
      return {episode, name: safeName(name) + '.zh-Hans.' + (episode.hasOriginal ? 'ass' : 'srt'),
        writable: bound?.from === '可写媒体目录样例'};
    }));
    const selectedExports = computed(() => exportRows.value.filter(row => chosenEpisodes.value.includes(row.episode.name)));
    const canSaveToVideo = computed(() => selectedExports.value.length > 0 && selectedExports.value.every(row => row.writable));

    watch([project, reviewStage], () => {
      if (reviewStage.value !== 'export') return;
      chosenEpisodes.value = exportRows.value.map(row => row.episode.name);
      destination.value = canSaveToVideo.value ? 'video' : 'browser';
      conflictFiles.value = [];
      deliveryMessage.value = '';
    }, {immediate: true});
    watch(canSaveToVideo, enabled => {if (!enabled) destination.value = 'browser';});
    watch([readyEpisodes, reviewEpisodes], () => {
      const current = project.value;
      const stage = allowedStage(current, current.stage);
      if (page.value === 'review' && current.stage !== stage) goStage(stage);
    });

    function downloadExports(files) {
      if (files.length === 1) downloadFile(files[0].name, files[0].content);
      else downloadFile(safeName(projectName.value || '字幕工坊') + '.字幕.zip', zipFiles(files));
      deliveryMessage.value = `已发起 ${files.length} 份字幕的浏览器下载`;
    }

    function saveToVideo(files, replace = false) {
      const deliveries = project.value.deliveries;
      const conflicts = [];
      let saved = 0;
      for (const file of files) {
        if (!replace && Object.hasOwn(deliveries, file.name) && deliveries[file.name] !== file.content) conflicts.push(file);
        else {
          deliveries[file.name] = file.content;
          saved++;
        }
      }
      touch();
      conflictFiles.value = conflicts;
      deliveryMessage.value = `已模拟保存 ${saved} 份${conflicts.length ? `，${conflicts.length} 份同名字幕内容不同` : ''}`;
    }

    function deliverSelected() {
      const files = selectedExports.value.map(({episode, name}) => ({name,
        content: episode.hasOriginal ? bilingualContent(episode) : chineseContent(episode)}));
      if (!files.length) return;
      if (destination.value === 'video' && canSaveToVideo.value) saveToVideo(files);
      else downloadExports(files);
    }

    function resolveConflict(replace) {
      const files = conflictFiles.value;
      conflictFiles.value = [];
      if (replace) saveToVideo(files, true);
      else downloadExports(files);
    }

    function backupProject() {
      downloadFile(safeName(projectName.value || '字幕工坊') + '.subforge-preview.json',
        JSON.stringify({format: 'subforge-preview-v1', project: project.value}));
    }

    async function restoreProject(event) {
      const file = event.target.files[0];
      event.target.value = '';
      if (!file) return;
      try {
        const {format, project: copy} = JSON.parse(await file.text());
        if (format !== 'subforge-preview-v1' || !copy?.id || !Array.isArray(copy.cards)
          || !copy.cards.every(card => Array.isArray(card.files) && card.files.every(item => typeof item.name === 'string'))
          || !Array.isArray(copy.episodes) || !copy.episodes.every(episode => Array.isArray(episode.cues)
            && episode.cues.every(cue => typeof cue.text === 'string'))) throw new Error('Invalid backup');
        copy.title = (copy.title || suggestedTitle(copy.cards) || '字幕工程') + '（恢复）';
        copy.id = crypto.randomUUID();
        copy.updated = Date.now();
        projects.value.push(copy);
        finishQueued();
        navigate('project/' + copy.id);
        notice('已恢复为独立工程');
      } catch {
        notice('无法恢复，请选择由此预览生成的 JSON 备份');
      }
    }
    const dialogTitle = computed(() => ({
      examples: '载入样例',
      source: dialog.method === 'local' ? '本机路径' : '远程来源',
      media: '编辑作品关联'
    })[dialog.type] || '');

    return {page, pageTitle, menuOpen, project, projectRows, search, formatDate, backupInput, restoreProject, backupProject,
      activeCards, navigate, addFiles, addDropped, removeFile, activeFiles, notice, toast, touch,
      dialog, dialogTitle, exampleOptions, openExamples, loadExample, openSource, sourceFieldLabel, serverOptions,
      findSource, useSource, media, projectName, association, providerOptions, openMedia, searchMedia, isCurrentMedia, selectMedia, mediaUrl,
      reviewMode, hasReviewVideo, hasOriginal, timingOptions, timing, openReview, reviewStage, reviewEpisodes,
      currentEpisode, selectedCue, cueId, selectEpisode, editCue, reviewedEpisode, episodeReady, reviewedTotal, cueTotal,
      visibleCues, confirmableCues, needsAttention, reviewFilter, reviewFilters, reviewLabels, reviewStatus,
      choiceOptions, reviewChoice, reviewText, chooseReview, confirmEpisode,
      episodeOverview, pending, readyEpisodes, goStage, prepareChinese, exportRows, chosenEpisodes,
      destination, canSaveToVideo, deliverSelected, deliveryMessage, conflictFiles, resolveConflict,
      sync, renamePairs, matchedCount, unpairedSubtitles, unpairedCount, subtitleChoices, chooseRenameSubtitle, pairRenameByOrder,
      downloadRenameSample, settings, settingsMessage, saveSettings};
  }
}).use(Quasar, {config: {dark: true, brand: {primary: '#f5c2e7', dark: '#181825', 'dark-page': '#1e1e2e'}}})
  .mount('#subforge-preview');
