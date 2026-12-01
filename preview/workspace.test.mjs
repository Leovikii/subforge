import assert from 'node:assert/strict';
import test from 'node:test';
import {deliverable, reviewChoice, reviewStatus, reviewText} from './workspace.js';

test('older drafts keep their adopted suggestion, original or custom text', () => {
  const cue = {suggestion: '建议稿', current: '现译', confirmed: true};
  for (const [text, expected] of [['建议稿', 'suggestion'], ['现译', 'keep'], ['旧手改', 'manual']]) {
    const saved = {...cue, text};
    assert.equal(reviewChoice(saved), expected);
    assert.equal(reviewText(saved), text);
    assert.equal(reviewStatus(saved), 'confirmed');
  }
});

test('a keep recommendation uses the existing text and unresolved cues block delivery', () => {
  const cue = {choice: 'suggestion', suggestion: null, current: '现译', confirmed: false};
  assert.equal(reviewText(cue), '现译');
  assert.equal(reviewStatus(cue), 'pending');
  assert.equal(reviewStatus({...cue, suggestion: ''}), 'blocked');
  assert.equal(reviewStatus({...cue, choice: 'manual', manualText: '  '}), 'blocked');
  assert.equal(reviewStatus({...cue, blockingReason: '需要确认拆分'}), 'blocked');

  const episode = {hasOriginal: true, cues: [{...cue, confirmed: true}]};
  const project = {episodes: [episode]};
  assert.deepEqual(deliverable(project), [episode]);
  episode.cues[0].confirmed = false;
  assert.deepEqual(deliverable(project), []);
});
