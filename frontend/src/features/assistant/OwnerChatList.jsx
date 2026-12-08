import { useState } from 'react';
import './owner-chat-list.css';

function updatedTime(value) {
  const date = new Date(value || '');
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

export default function OwnerChatList({ conversations, activeId, loading, error, hasMore, busy, onOpen, onNew, onRetry, onLoadMore, onRename }) {
  const [editingId, setEditingId] = useState('');
  const [draftTitle, setDraftTitle] = useState('');
  const [savingId, setSavingId] = useState('');
  const [renameError, setRenameError] = useState('');

  function stopEditing() {
    setEditingId('');
    setDraftTitle('');
    setRenameError('');
  }

  function startEditing(chat) {
    setEditingId(chat.conversation_id);
    setDraftTitle(String(chat.title || ''));
    setRenameError('');
  }

  async function saveRename(event, chat) {
    event.preventDefault();
    const title = draftTitle.trim();
    if (!title || title.length > 72) {
      setRenameError('Enter a chat name between 1 and 72 characters.');
      return;
    }
    if (title === chat.title) {
      stopEditing();
      return;
    }
    setSavingId(chat.conversation_id);
    setRenameError('');
    try {
      await onRename(chat.conversation_id, title);
      stopEditing();
    } catch (error) {
      setRenameError(error.message || 'Could not rename this chat.');
    } finally {
      setSavingId('');
    }
  }

  return (
    <section className="owner-chat-list" aria-label="Saved owner chats">
      <div className="owner-chat-list__header">
        <h3>Recent chats</h3>
        <button type="button" className="owner-chat-list__new" onClick={() => { stopEditing(); onNew(); }} disabled={busy || Boolean(savingId)}>+ New chat</button>
      </div>
      {loading && conversations.length === 0 && <p className="owner-chat-list__status" role="status">Loading chats…</p>}
      {error && <p className="owner-chat-list__status owner-chat-list__status--error" role="alert">{error} <button type="button" onClick={onRetry}>Retry</button></p>}
      {!loading && !error && conversations.length === 0 && <p className="owner-chat-list__status">Your saved chats will appear here.</p>}
      {conversations.length > 0 && (
        <nav className="owner-chat-list__items" aria-label="Chat history">
          {conversations.map((chat) => {
            const title = String(chat.title || 'Untitled chat').trim().slice(0, 100) || 'Untitled chat';
            return (
              <div className="owner-chat-list__row" key={chat.conversation_id}>
                {editingId === chat.conversation_id ? (
                  <form className="owner-chat-list__edit" onSubmit={(event) => saveRename(event, chat)}>
                    <label htmlFor={`chat-title-${chat.conversation_id}`}>Chat name</label>
                    <input
                      id={`chat-title-${chat.conversation_id}`}
                      autoFocus
                      type="text"
                      maxLength="72"
                      value={draftTitle}
                      disabled={Boolean(savingId)}
                      onChange={(event) => setDraftTitle(event.target.value)}
                      onKeyDown={(event) => { if (event.key === 'Escape') { event.preventDefault(); stopEditing(); } }}
                    />
                    {renameError && <span className="owner-chat-list__status--error" role="alert">{renameError}</span>}
                    <div className="owner-chat-list__edit-actions">
                      <button type="submit" disabled={busy || Boolean(savingId) || !draftTitle.trim()}>Save</button>
                      <button type="button" onClick={stopEditing} disabled={Boolean(savingId)}>Cancel</button>
                    </div>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      className="owner-chat-list__item"
                      aria-current={chat.conversation_id === activeId ? 'page' : undefined}
                      onClick={() => { stopEditing(); onOpen(chat.conversation_id); }}
                      disabled={busy || Boolean(savingId)}
                      title={title}
                    >
                      <span className="owner-chat-list__title" dir="auto">{title}</span>
                      <span className="owner-chat-list__meta">
                        {chat.pending_review && <span className="owner-chat-list__pending">Review needed</span>}
                        {chat.updated_at && <time dateTime={chat.updated_at}>{updatedTime(chat.updated_at)}</time>}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="owner-chat-list__rename"
                      onClick={() => startEditing(chat)}
                      disabled={busy || Boolean(savingId) || loading}
                      aria-label={`Rename chat: ${title}`}
                    >Rename</button>
                  </>
                )}
              </div>
            );
          })}
        </nav>
      )}
      {loading && conversations.length > 0 && <p className="owner-chat-list__status" role="status">Updating chats…</p>}
      {hasMore && !error && <button type="button" className="owner-chat-list__more" onClick={onLoadMore} disabled={loading || busy || Boolean(savingId)}>Load older chats</button>}
    </section>
  );
}
