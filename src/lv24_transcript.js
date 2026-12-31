function showEvent(event, transcript) {
  if (!event || !transcript) return;

  let stream, label, field;
  switch (event.type) {
    case 'conversation.item.input_audio_transcription.delta':
    case 'conversation.item.input_audio_transcription.completed':
      stream = 'input';
      label = 'You: ';
      field = event.type.endsWith('.delta') ? 'delta' : 'transcript';
      break;
    case 'response.output_audio_transcript.delta':
    case 'response.output_audio_transcript.done':
      stream = 'audio';
      label = 'Assistant: ';
      field = event.type.endsWith('.delta') ? 'delta' : 'transcript';
      break;
    case 'response.output_text.delta':
    case 'response.output_text.done':
      stream = 'text';
      label = 'Assistant: ';
      field = event.type.endsWith('.delta') ? 'delta' : 'text';
      break;
    default:
      return;
  }

  const final = field !== 'delta';
  const text = event[field];
  if (typeof text !== 'string' || (!final && !text)) return;

  const maxRows = 100;
  const maxText = 4096;
  const index = (value) => Number.isSafeInteger(value) && value >= 0 ? value : 0;
  const validID = (value) => typeof value === 'string' && value.length > 0 && value.length <= 256;
  if ((event.item_id != null && !validID(event.item_id)) ||
      (event.response_id != null && !validID(event.response_id))) return;
  const identity = event.item_id ? ['item', event.item_id] : event.response_id
    ? ['response', event.response_id, index(event.output_index)] : [];
  const key = JSON.stringify([stream, index(event.content_index), ...identity]);

  // Keep reconciliation state on the retained rows so clearing the DOM resets it.
  const rows = transcript.children;
  let row;
  for (let i = rows.length - 1; i >= Math.max(0, rows.length - maxRows); i--) {
    if (rows[i].dataset.liveTranscriptKey === key) {
      row = rows[i];
      break;
    }
  }
  const clipped = text.slice(0, maxText);
  if (row && row.dataset.liveTranscriptDone === '1') {
    if (identity.length || (final && row.textContent === label + clipped)) return;
    // Without IDs a new delta (or different final) starts another row.
    row = undefined;
  }
  if (!row) {
    row = transcript.ownerDocument.createElement('p');
    row.dataset.liveTranscriptKey = key;
    row.style.whiteSpace = 'pre-wrap';
    row.style.overflowWrap = 'anywhere';
    transcript.appendChild(row);
    while (rows.length > maxRows) transcript.removeChild(rows[0]);
  }
  if (final) {
    row.textContent = label + clipped;
    row.dataset.liveTranscriptDone = '1';
  } else {
    const previous = row.textContent || label;
    const remaining = label.length + maxText - previous.length;
    if (remaining > 0) row.textContent = previous + clipped.slice(0, remaining);
  }
}
