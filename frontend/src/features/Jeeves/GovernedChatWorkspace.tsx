import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator, KeyboardAvoidingView, Modal, Platform, SafeAreaView,
  ScrollView, Text, TextInput, TouchableOpacity, View, useWindowDimensions,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useLocalSearchParams, useRouter } from 'expo-router';
import * as Clipboard from 'expo-clipboard';
import * as DocumentPicker from 'expo-document-picker';
import { useChatController } from '../../product/useChatController';
import { getAuthEpoch, getAuthToken, subscribeAuthChanges } from '../../auth/gameforgeAuth';
import { resolveAssistantMemoryReference, type ConversationMemoryReference, type ConversationMessage, type ConversationThread } from '../../product/governedConversationClient';
import { attachmentCapabilities, CHAT_ATTACHMENT_MIMES, deleteChatAttachment, readPickedAttachment, uploadAllChatAttachments, uploadChatAttachment } from './chatFiles';
import MessageContent from './MessageContent';
import JeevesRuntimeStatus from './JeevesRuntimeStatus';
import ChatModelCapabilities from './ChatModelCapabilities';
import ChatAnswerDetails from './ChatAnswerDetails';
import ChatCooperationDetails from './ChatCooperationDetails';
import ChatResponseReviewControl from './ChatResponseReviewControl';
import ChatMemoryControl from './ChatMemoryControl';
import ProjectNotesPanel from './ProjectNotesPanel';
import WorkflowTemplatePicker from './WorkflowTemplatePicker';
import type { WorkflowTemplate } from '../../product/aiWorkflowClient';
import { cooperationConfigurationIssues, reviewedResponsePolicy } from '../../product/chatCooperation';
import { chatProgressLabel } from '../../product/chatProgress';
import { useChatReadiness } from '../../product/useChatReadiness';
import { chatReadinessMessage } from '../../product/chatSessionClient';
import { MAX_CONTEXT } from './workspace';
import { getJeevesRequestContext } from '../../state/settingsStore';
import ChatTaskActions from './workbench/ChatTaskActions';
import ChatSceneActions from './ChatSceneActions';
import ChatStoryActions from './ChatStoryActions';
import DragonCompanionPanel from './companion/DragonCompanionPanel';
import DragonDemoPlayer from './companion/DragonDemoPlayer';
import { useDragonAcademy } from './companion/useDragonAcademy';
import ChatAttachments from './ChatAttachments';
import { saveChatExport } from './ChatExport';
import s, { colors as C } from './ChatWorkspace.styles';

const MAX_MESSAGE_LENGTH = 32000;
const ACCEPTED_FILES: string[] = [...CHAT_ATTACHMENT_MIMES];
const STARTERS: { icon: Icon; title: string; detail: string; prompt: string }[] = [
  { icon: 'bulb-outline', title: 'Explore an idea', detail: 'Find a practical way to get started.', prompt: 'Help me think through an idea. Ask me what I want to build and what constraints matter.' },
  { icon: 'code-slash-outline', title: 'Work through code', detail: 'Explain, improve, or debug a problem.', prompt: 'Help me work through a coding problem. Ask me for the code, what I expect, and what happens instead.' },
  { icon: 'school-outline', title: 'Learn something', detail: 'Build understanding, one step at a time.', prompt: 'Help me learn a topic. First ask what I want to understand and how much I already know.' },
  { icon: 'list-outline', title: 'Make a plan', detail: 'Turn a goal into manageable next steps.', prompt: 'Help me make a realistic plan. Ask about my goal, available time, and the main obstacles.' },
];
type Icon = keyof typeof Ionicons.glyphMap;
type UploadedFile = Awaited<ReturnType<typeof uploadChatAttachment>>;
type ManageAction = 'menu' | 'rename' | 'delete' | 'export';

function Button({ icon, label, onPress, disabled = false, primary = false, danger = false }: {
  icon?: Icon; label: string; onPress: () => void; disabled?: boolean; primary?: boolean; danger?: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={label}
    accessibilityState={{ disabled }} onPress={onPress} disabled={disabled}
    style={[s.button, primary && s.primaryButton, danger && s.dangerButton, disabled && s.disabled]}>
    {icon && <Ionicons name={icon} size={17} color={danger ? C.danger : C.text} />}
    <Text style={[s.buttonText, danger && s.dangerText]}>{label}</Text>
  </TouchableOpacity>;
}

function IconButton({ icon, label, onPress, disabled = false }: {
  icon: Icon; label: string; onPress: () => void; disabled?: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={label}
    accessibilityState={{ disabled }} disabled={disabled} onPress={onPress}
    style={[s.iconButton, disabled && s.disabled]}>
    <Ionicons name={icon} size={20} color={C.textMuted} />
  </TouchableOpacity>;
}

function MiniButton({ icon, label, onPress, disabled = false }: {
  icon: Icon; label: string; onPress: () => void; disabled?: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={label} accessibilityState={{ disabled }}
    onPress={onPress} disabled={disabled} style={[s.miniButton, disabled && s.disabled]}>
    <Ionicons name={icon} size={15} color={C.textMuted} /><Text style={s.miniText}>{label}</Text>
  </TouchableOpacity>;
}

function Dialog({ title, close, children }: { title: string; close: () => void; children: React.ReactNode }) {
  return <Modal transparent animationType="fade" onRequestClose={close} visible>
    <KeyboardAvoidingView style={s.modalKeyboard} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
    <View style={s.overlay}><View style={s.dialog} accessibilityViewIsModal>
      <View style={s.between}><Text accessibilityRole="header" style={s.dialogTitle}>{title}</Text>
        <IconButton icon="close-outline" label={`Close ${title}`} onPress={close} /></View>
      {children}
    </View></View></KeyboardAvoidingView>
  </Modal>;
}

function MessageCard({ message, busy, notify, edit, regenerate, cooperation, reviewStopped, onUseMemory, memorySelectionDisabled = false }: {
  message: ConversationMessage; busy: boolean; notify: (text: string) => void;
  edit: (id: string, text: string) => Promise<void>; regenerate: (id: string) => Promise<void>;
  cooperation?: import('../../product/chatCooperation').ChatCooperationSummary;
  reviewStopped?: boolean;
  onUseMemory?: (reference: string) => void;
  memorySelectionDisabled?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(message.content || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const user = message.author_type === 'user';
  const text = message.content || '';
  const attachmentRefs = message.attachment_refs.filter(reference => reference.startsWith('chat-attachment://'));
  const save = async () => {
    if (!draft.trim() || saving) return;
    setSaving(true); setError(null);
    try { await edit(message.message_id, draft.trim()); setEditing(false); }
    catch (caught) { setError(caught instanceof Error ? caught.message : 'This message could not be edited.'); }
    finally { setSaving(false); }
  };
  return <View style={[s.message, user ? s.userMessage : s.assistantMessage]}>
    <View style={s.row}>
      {!user && <View style={s.avatar}><Ionicons name="sparkles-outline" size={14} color={C.primaryHover} /></View>}
      <Text style={s.messageAuthor}>{user ? 'You' : 'Jeeves'}</Text>
    </View>
    {editing ? <>
      <TextInput value={draft} onChangeText={setDraft} multiline maxLength={MAX_MESSAGE_LENGTH}
        autoFocus editable={!saving} accessibilityLabel="Edit your message" style={s.editInput} />
      {error && <Text accessibilityRole="alert" style={s.errorText}>{error}</Text>}
      <View style={s.dialogActions}>
        <Button label="Cancel" disabled={saving} onPress={() => { setEditing(false); setError(null); }} />
        <Button label={saving ? 'Sending…' : 'Save & resend'} primary disabled={saving || !draft.trim() || busy}
          onPress={() => { void save(); }} />
      </View>
    </> : <>
      {user ? <Text selectable style={s.userText}>{text}</Text> : <MessageContent text={text} notify={notify} />}
      {!!attachmentRefs.length && <ChatAttachments references={attachmentRefs} threadId={message.thread_id} />}
      {cooperation && <ChatCooperationDetails summary={cooperation} stopped={reviewStopped} />}
      {!user && !!text.trim() && <>
        <ChatAnswerDetails message={message} onUseMemory={onUseMemory} disabled={busy || memorySelectionDisabled} />
        <ChatTaskActions text={text} conversationId={message.thread_id}
          messageId={message.message_id} notify={notify} />
        <ChatSceneActions text={text} conversationId={message.thread_id}
          messageId={message.message_id} notify={notify} />
        <ChatStoryActions text={text} conversationId={message.thread_id}
          messageId={message.message_id} notify={notify} />
      </>}
      <View style={s.messageActions}>
        <MiniButton icon={copied ? 'checkmark-outline' : 'copy-outline'} label={copied ? 'Copied' : 'Copy'}
          onPress={() => { void Clipboard.setStringAsync(text).then(() => setCopied(true)).catch(() => notify('Clipboard unavailable. Select the message text to copy it.')); }} />
        {user && <MiniButton icon="create-outline" label="Edit" disabled={busy}
          onPress={() => { setDraft(text); setEditing(true); }} />}
        {!user && <MiniButton icon="refresh-outline" label="Regenerate" disabled={busy}
          onPress={() => { void regenerate(message.message_id).catch(caught => notify(caught instanceof Error ? caught.message : 'The reply could not be regenerated.')); }} />}
      </View>
    </>}
  </View>;
}

function groupThreads(threads: ConversationThread[]) {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const week = today.getTime() - 6 * 86400000;
  const groups: { title: string; threads: ConversationThread[] }[] = [
    { title: 'Today', threads: [] }, { title: 'Previous 7 days', threads: [] }, { title: 'Earlier', threads: [] },
  ];
  for (const thread of [...threads].sort((a, b) => b.updated_at.localeCompare(a.updated_at))) {
    const timestamp = new Date(thread.updated_at).getTime();
    groups[timestamp >= today.getTime() ? 0 : timestamp >= week ? 1 : 2].threads.push(thread);
  }
  return groups.filter(group => group.threads.length);
}

function inferredMime(filename: string, supplied?: string) {
  const extension = filename.toLowerCase().split('.').at(-1);
  const types: Record<string, string> = {
    txt: 'text/plain', md: 'text/markdown', markdown: 'text/markdown', csv: 'text/csv',
    json: 'application/json', pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg',
    jpeg: 'image/jpeg', webp: 'image/webp', wav: 'audio/wav',
  };
  return supplied && ACCEPTED_FILES.includes(supplied) ? supplied : types[extension || ''] || supplied || 'application/octet-stream';
}

export type ChatWorkspaceProps = { initialThreadId?: string };

export default function ChatWorkspace({ initialThreadId }: ChatWorkspaceProps = {}) {
  const router = useRouter();
  const params = useLocalSearchParams<{ plan?: string; plan_receipt?: string; feature?: string }>();
  const { controller, state } = useChatController({ initialThreadId });
  const { readiness, refresh: refreshReadiness, error: readinessError, observedAt: readinessObservedAt } = useChatReadiness();
  const dragonAcademy = useDragonAcademy();
  const { width } = useWindowDimensions();
  const compact = width < 900;
  const narrow = width < 560;
  const [companionOpen, setCompanionOpen] = useState(width >= 900);
  const [composerHeight, setComposerHeight] = useState(180);
  const [headerHeight, setHeaderHeight] = useState(160);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [archived, setArchived] = useState(false);
  const notesEpoch = React.useSyncExternalStore(subscribeAuthChanges, getAuthEpoch, getAuthEpoch);
  const [notesOpenedAt, setNotesOpenedAt] = useState<number | null>(null);
  const [modelsOpen, setModelsOpen] = useState(false);
  const [reviewResponse, setReviewResponse] = useState(false);
  const [rememberVerifiedReplies, setRememberVerifiedReplies] = useState(false);
  const [selectedMemories, setSelectedMemories] = useState<Record<string, ConversationMemoryReference[]>>({});
  const [selectingMemory, setSelectingMemory] = useState(false);
  const memorySelectionOperation = useRef<symbol | null>(null);
  const [reviewPolicy, setReviewPolicy] = useState(reviewedResponsePolicy);
  const [reviewFieldError, setReviewFieldError] = useState<string | null>(null);
  const [outputTokens, setOutputTokens] = useState<number | null>(null);
  const [manage, setManage] = useState<{ thread: ConversationThread; action: ManageAction } | null>(null);
  const [renameTitle, setRenameTitle] = useState('');
  const [exportFormat, setExportFormat] = useState<'json' | 'markdown'>('markdown');
  const [mutationBusy, setMutationBusy] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [files, setFiles] = useState<Record<string, UploadedFile[]>>({});
  const [attachmentConsent, setAttachmentConsent] = useState(false);
  const [filetreeOpen, setFiletreeOpen] = useState(false);
  const [consentChecked, setConsentChecked] = useState(false);
  const [attachmentTypes, setAttachmentTypes] = useState<string[]>([]);
  const [checkingAttachments, setCheckingAttachments] = useState(false);
  const [capabilitiesError, setCapabilitiesError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [focused, setFocused] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [newBelow, setNewBelow] = useState(false);
  const scroll = useRef<React.ElementRef<typeof ScrollView>>(null);
  const input = useRef<TextInput>(null);
  const searchInput = useRef<TextInput>(null);
  const nearBottom = useRef(true);
  const uploadController = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const sending = useRef<symbol | null>(null);
  const creatingRef = useRef<symbol | null>(null);
  const accountToken = getAuthToken();
  const previousAccountToken = useRef(accountToken);
  const draftAccountScope = useRef<string | null>(null);
  const recoveryDrafts = useRef(new Map<string, { key: string; text: string }>());
  const acceptedPlanHandoff = useRef<string | null>(null);
  const liveController = useRef(controller);
  liveController.current = controller;
  const threadId = state.activeThread?.thread_id || '__new';
  const threadIdRef = useRef(threadId);
  threadIdRef.current = threadId;
  const accountDraftsReady = state.accountScope !== null
    && (draftAccountScope.current === null || draftAccountScope.current === state.accountScope);
  const draft = accountDraftsReady ? drafts[threadId] || '' : '';
  const attached = accountDraftsReady ? files[threadId] || [] : [];
  const memoryReferences = accountDraftsReady ? selectedMemories[threadId] || [] : [];
  const busy = ['submitting', 'streaming', 'reconnecting', 'cancelling'].includes(state.status);
  const loading = state.status === 'loading';
  // Readiness is observed independently of the controller's model catalog.
  // When an operator activates a provider after installation, update the
  // selectable inventory without silently changing a saved model preference.
  // Never change the selected model for an admitted/pending canonical turn.
  const currentCatalogKey = state.models.map(model =>
    [model.id, model.available, model.selectable].join(':')).sort().join('|');
  const observedCatalogKey = readiness?.available === true
    ? readiness.models.models.map(model =>
      [model.id, model.available, model.selectable].join(':')).sort().join('|')
    : '';
  const catalogSyncAttempt = useRef<{ controller: typeof controller; key: string } | null>(null);
  useEffect(() => {
    if (!observedCatalogKey || !state.ready || state.pending || busy || loading
      || observedCatalogKey === currentCatalogKey) return;
    if (catalogSyncAttempt.current?.controller === controller
      && catalogSyncAttempt.current.key === observedCatalogKey) return;
    catalogSyncAttempt.current = { controller, key: observedCatalogKey };
    void controller.refreshModels();
  }, [controller, currentCatalogKey, observedCatalogKey, busy, loading, state.pending, state.ready]);
  const refreshChatConnection = useCallback(async () => {
    // A pending canonical turn retains its selected model and engine epoch.
    if (controller.getSnapshot().pending) {
      await refreshReadiness();
      return;
    }
    await Promise.all([controller.refreshModels(), refreshReadiness()]);
  }, [controller, refreshReadiness]);
  // A stale saved choice or an engine that advertises hosted/advisory
  // generators must never become Jeeves. Never auto-rewrite an admitted turn
  // to the local model; require the owner to select the actual local identity.
  const jeevesModels = state.models.filter(model => model.provider_id === 'local'
    && model.model_id === 'jeeves' && model.credential_free);
  const localOnlyCatalog = state.models.length === 1 && jeevesModels.length === 1
    && readiness?.models.models.length === 1
    && readiness.models.models[0]?.provider_id === 'local'
    && readiness.models.models[0]?.model_id === 'jeeves'
    && readiness.models.models[0]?.credential_free === true;
  const selectedModel = jeevesModels.find(model => model.id === state.selectedModelId);
  const observedModel = readiness?.models.models.find(model => model.id === selectedModel?.id
    && model.provider_id === 'local' && model.model_id === 'jeeves' && model.credential_free);
  const modelReady = localOnlyCatalog && readiness?.available === true
    && selectedModel?.active === true && selectedModel.available && selectedModel.selectable
    && observedModel?.active === true && observedModel.available && observedModel.selectable;
  const observedOutputLimit = selectedModel && observedModel
    ? Math.min(selectedModel.max_output_tokens ?? 0, observedModel.max_output_tokens) : undefined;
  const answerTokenLimit = Math.min(outputTokens ?? selectedModel?.default_output_tokens ?? 1024, observedOutputLimit ?? 1024);
  const reviewAvailable = readiness?.capabilities.cooperative_review === true;
  const reviewIssues = cooperationConfigurationIssues(reviewPolicy, readiness?.models.models ?? [], answerTokenLimit);
  const reviewBudgetReady = !reviewResponse || reviewAvailable && !reviewFieldError && reviewIssues.length === 0;
  const canSend = accountDraftsReady && !!draft.trim() && !state.pending && !busy && !loading && !uploading && !creating && !selectingMemory && state.ready && modelReady && reviewBudgetReady && state.activeThread?.state !== 'archived';
  const workflowDraftReady = !state.pending && !busy && !loading && !uploading && !creating && state.ready && state.activeThread?.state !== 'archived';
  const workflowContextKey = JSON.stringify([
    threadId, state.selectedModelId, modelReady, reviewAvailable, observedOutputLimit,
    selectedModel?.activation, observedModel?.activation,
  ]);
  const workflowUnavailableReason = (value: WorkflowTemplate): string | null => {
    if (value.surface !== 'chat') return 'Choose a chat template for this composer.';
    const live = controller.getSnapshot();
    if (!workflowDraftReady || !live.ready || live.pending || ['loading', 'submitting', 'streaming', 'reconnecting', 'cancelling'].includes(live.status)
      || live.activeThread?.thread_id !== state.activeThread?.thread_id || live.activeThread?.state === 'archived') return 'Resolve the current turn before changing the next message settings.';
    if (!modelReady || !Number.isSafeInteger(observedOutputLimit)) return 'Choose an available model and refresh its output limits before applying a template.';
    if (value.settings.max_tokens > observedOutputLimit!) return `This template needs ${value.settings.max_tokens.toLocaleString()} answer tokens; the selected model permits ${observedOutputLimit!.toLocaleString()}.`;
    if (value.settings.review_response) {
      if (!reviewAvailable) return 'Cooperative response review is unavailable for the current account and engine.';
      return reviewFieldError || cooperationConfigurationIssues(reviewPolicy, readiness?.models.models ?? [], value.settings.max_tokens)[0] || null;
    }
    return null;
  };
  const applyWorkflowTemplate = (value: WorkflowTemplate) => {
    const reason = workflowUnavailableReason(value);
    if (reason || value.surface !== 'chat') throw new Error(reason || 'Choose a chat template.');
    setOutputTokens(value.settings.max_tokens);
    setReviewResponse(value.settings.review_response);
  };
  const messages = state.messages.filter(message => message.author_type === 'user' || message.author_type === 'assistant');
  const attachedMessages = messages.filter(message => message.attachment_refs.some(reference => reference.startsWith('chat-attachment://')));
  const pending = state.pending?.threadId === state.activeThread?.thread_id ? state.pending : null;
  const threadGroups = useMemo(() => groupThreads(state.threads.filter(thread =>
    thread.state === (archived ? 'archived' : 'active') && (!query.trim() || thread.title.toLowerCase().includes(query.trim().toLowerCase()))
  )), [state.threads, archived, query]);
  const notify = useCallback((text: string) => setToast(text), []);
  const run = useCallback((action: () => Promise<void>) => {
    void action().catch(caught => {
      if (accountToken === getAuthToken() && liveController.current === controller) notify(caught instanceof Error ? caught.message : 'This action could not be completed.');
    });
  }, [notify, accountToken, controller]);
  const setDraft = (value: string) => {
    if (accountDraftsReady && accountToken === getAuthToken() && liveController.current === controller) setDrafts(current => ({ ...current, [threadId]: value }));
  };
  useEffect(() => {
    const plan = typeof params.plan === 'string' ? params.plan : '';
    const receipt = typeof params.plan_receipt === 'string' ? params.plan_receipt : '';
    const feature = typeof params.feature === 'string' ? params.feature : '';
    if (!accountDraftsReady || !state.ready || draft || acceptedPlanHandoff.current === receipt
      || !/^[a-f0-9]{64}$/.test(receipt) || !plan.trim() || plan.length > 12000
      || !feature.trim() || feature.length > 160) return;
    acceptedPlanHandoff.current = receipt;
    setDrafts(current => ({ ...current, [threadId]: [
      `Help me turn the governed implementation plan for "${feature}" into a concrete repository change.`,
      `Planning receipt: ${receipt}`,
      '', plan,
      '', 'Inspect the current repository before proposing actions. Preserve authorization boundaries and ask before any irreversible external action.',
    ].join('\n') }));
    setToast('Implementation plan loaded into the composer. Review it before sending.');
    requestAnimationFrame(() => input.current?.focus());
  }, [params.plan, params.plan_receipt, params.feature, accountDraftsReady, state.ready, draft, threadId]);
  const scrollToBottom = useCallback((animated = true) => {
    scroll.current?.scrollToEnd({ animated }); nearBottom.current = true; setNewBelow(false);
  }, []);
  const createConversation = useCallback(async () => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || creatingRef.current || busy || loading || uploading) return;
    const operation = Symbol('create-conversation'); creatingRef.current = operation;
    const creatingAccount = getAuthToken();
    setCreating(true); setSidebarOpen(false);
    try {
      await controller.newConversation();
      if (creatingAccount === getAuthToken() && liveController.current === controller) input.current?.focus();
    } finally {
      if (creatingRef.current === operation) { creatingRef.current = null; if (mounted.current) setCreating(false); }
    }
  }, [controller, accountToken, busy, loading, uploading]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; uploadController.current?.abort(); };
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 3500);
    return () => clearTimeout(timer);
  }, [toast]);
  useEffect(() => {
    if (state.error?.kind !== 'authorization') return;
    setNotesOpenedAt(null);
    uploadController.current?.abort();
    setFiles({}); setManage(null); setAttachmentConsent(false); setFiletreeOpen(false);
    setSelectedMemories({}); setSelectingMemory(false); memorySelectionOperation.current = null;
    setRememberVerifiedReplies(false); setReviewResponse(false); setReviewPolicy(reviewedResponsePolicy()); setReviewFieldError(null); setOutputTokens(null);
  }, [state.error?.kind]);
  useEffect(() => {
    if (previousAccountToken.current === accountToken) return;
    previousAccountToken.current = accountToken;
    uploadController.current?.abort(); uploadController.current = null;
    sending.current = null; creatingRef.current = null;
    setUploading(false); setCreating(false); setMutationBusy(false); setDialogError(null); setUploadError(null); setToast(null); setModelsOpen(false);
    setFiles({}); setManage(null); setAttachmentConsent(false); setFiletreeOpen(false);
    setSelectedMemories({}); setSelectingMemory(false); memorySelectionOperation.current = null;
    setRememberVerifiedReplies(false); setReviewResponse(false); setReviewPolicy(reviewedResponsePolicy()); setReviewFieldError(null); setOutputTokens(null);
  }, [accountToken]);
  useEffect(() => {
    if (state.accountScope === null) return;
    if (draftAccountScope.current !== null && draftAccountScope.current !== state.accountScope) {
      setDrafts({}); recoveryDrafts.current.clear(); setRememberVerifiedReplies(false); setSelectedMemories({}); memorySelectionOperation.current = null; setSelectingMemory(false);
    }
    draftAccountScope.current = state.accountScope;
  }, [state.accountScope]);
  useEffect(() => {
    if (!accountDraftsReady || loading) return;
    const restored = recoveryDrafts.current.get(threadId);
    if (!restored) return;
    const admitted = state.pending?.idempotencyKey === restored.key && state.pending.accepted;
    const settled = !state.pending && state.messages.some(message => message.author_type === 'user' && message.idempotency_key === restored.key);
    if (!admitted && !settled) return;
    recoveryDrafts.current.delete(threadId);
    setDrafts(current => current[threadId] === restored.text ? { ...current, [threadId]: '' } : current);
  }, [accountDraftsReady, loading, state.pending, state.messages, threadId]);
  useEffect(() => {
    if (!attachmentConsent) return;
    const abort = new AbortController();
    setCheckingAttachments(true); setCapabilitiesError(null); setAttachmentTypes([]);
    void attachmentCapabilities({ signal: abort.signal }).then(result => {
      if (abort.signal.aborted) return;
      if (!Array.isArray(result?.types) || result.types.length > 32) throw new Error('File attachment availability could not be read.');
      const available = [...new Set<string>(result.types.filter((entry: { media_type?: unknown; available?: unknown }) =>
        entry?.available === true && typeof entry.media_type === 'string' && ACCEPTED_FILES.includes(entry.media_type)
      ).map((entry: { media_type: string }) => entry.media_type))];
      setAttachmentTypes(available);
      if (!available.length) setCapabilitiesError('Files cannot be attached right now. Try again later.');
    }).catch(caught => { if (!abort.signal.aborted) setCapabilitiesError(caught instanceof Error ? caught.message : 'File attachments are unavailable.'); })
      .finally(() => { if (!abort.signal.aborted) setCheckingAttachments(false); });
    return () => abort.abort();
  }, [attachmentConsent]);
  useEffect(() => {
    if (!state.ready) return;
    const timer = setTimeout(() => run(() => controller.refreshThreads({ query: query.trim(), includeArchived: archived })), 250);
    return () => clearTimeout(timer);
  }, [archived, controller, query, run, state.ready]);
  useEffect(() => {
    nearBottom.current = true; setNewBelow(false); setUploadError(null);
    const timer = setTimeout(() => scrollToBottom(false), 30);
    return () => clearTimeout(timer);
  }, [threadId, scrollToBottom]);
  useEffect(() => {
    if (nearBottom.current) {
      const timer = setTimeout(() => scrollToBottom(false), 40);
      return () => clearTimeout(timer);
    }
    setNewBelow(true);
  }, [messages.length, pending?.streamText, scrollToBottom]);
  useEffect(() => {
    if (Platform.OS !== 'web' || typeof document === 'undefined') return;
    const handler = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === 'o') {
        event.preventDefault();
        run(createConversation);
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (compact) setSidebarOpen(true);
        else searchInput.current?.focus();
      }
      if (event.key === 'Escape') {
        setModelsOpen(false); setSidebarOpen(false);
        if (!mutationBusy) setManage(null);
        setAttachmentConsent(false);
      }
    };
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [createConversation, compact, mutationBusy, run]);

  useEffect(() => { memorySelectionOperation.current = null; setSelectingMemory(false); }, [threadId]);

  const selectMemory = async (reference: string) => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || !accountDraftsReady
      || state.pending || busy || loading || memorySelectionOperation.current || memoryReferences.length >= 8) return;
    const operation = Symbol('select-memory'); memorySelectionOperation.current = operation;
    const origin = threadId; const owner = getAuthToken();
    setSelectingMemory(true);
    try {
      const selected = await resolveAssistantMemoryReference(reference);
      if (owner !== getAuthToken() || liveController.current !== controller || threadIdRef.current !== origin
        || memorySelectionOperation.current !== operation || controller.getSnapshot().pending) return;
      setSelectedMemories(current => {
        const existing = current[origin] || [];
        return existing.some(value => value.memory_id === selected.memory_id && value.namespace === selected.namespace)
          ? current : { ...current, [origin]: [...existing, selected].slice(0, 8) };
      });
    } catch (error) {
      if (owner === getAuthToken() && liveController.current === controller && threadIdRef.current === origin) {
        notify(error instanceof Error ? error.message : 'Memory was not selected.');
      }
    } finally {
      if (memorySelectionOperation.current === operation) { memorySelectionOperation.current = null; setSelectingMemory(false); }
    }
  };

  const send = async () => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || !canSend || sending.current || memorySelectionOperation.current) return;
    let preferenceContext: string;
    try {
      preferenceContext = getJeevesRequestContext('', MAX_CONTEXT);
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Jeeves preferences exceed the request context bound.');
      return; // Keep the draft and attachments intact.
    }
    const operation = Symbol('send-chat'); sending.current = operation;
    const sendingAccount = getAuthToken();
    const text = draft.trim();
    const origin = threadId;
    const attachments = attached.map(file => file.attachmentRef);
    setDrafts(current => ({ ...current, [origin]: '' }));
    nearBottom.current = true; setNewBelow(false);
    try {
      await controller.send(text, {
        attachmentRefs: attachments,
        memoryReferences: memoryReferences.map(value => ({ ...value })),
        ...(rememberVerifiedReplies ? { memoryPolicy: { persist_verified_response: true, kind: 'semantic' as const, namespace: 'assistant' } } : {}),
        maxOutputTokens: answerTokenLimit,
        ...(reviewResponse ? { cooperation: reviewPolicy } : {}),
        ...(preferenceContext ? { context: preferenceContext } : {}),
      });
      const next = controller.getSnapshot();
      if (sendingAccount !== getAuthToken() || liveController.current !== controller) return;
      if (next.pending || next.status === 'idle') {
        // The exact saved turn owns its attachment references even when its
        // submission response is ambiguous. Reuse goes through Resume only.
        setFiles(current => ({ ...current, [origin]: [] }));
        setSelectedMemories(current => ({ ...current, [origin]: [] }));
        if (next.pending && !next.pending.accepted) {
          const destination = next.pending.threadId;
          recoveryDrafts.current.set(destination, { key: next.pending.idempotencyKey, text });
          setDrafts(current => current[destination] ? current : { ...current, [destination]: text });
        }
      } else if (next.error) {
        const destination = origin === '__new' ? next.activeThread?.thread_id ?? origin : origin;
        setDrafts(current => current[destination] ? current : { ...current, [destination]: text });
      }
    } catch (caught) {
      if (sendingAccount === getAuthToken() && liveController.current === controller) {
        const next = controller.getSnapshot();
        // A pending turn already preserves the text and original request.
        // Restore only pre-admission failures to the visible created thread.
        if (!next.pending) {
          const destination = origin === '__new' ? next.activeThread?.thread_id ?? origin : origin;
          setDrafts(current => current[destination] ? current : { ...current, [destination]: text });
        } else {
          setFiles(current => ({ ...current, [origin]: [] }));
          setSelectedMemories(current => ({ ...current, [origin]: [] }));
          if (!next.pending.accepted) {
            const destination = next.pending.threadId;
            recoveryDrafts.current.set(destination, { key: next.pending.idempotencyKey, text });
            setDrafts(current => current[destination] ? current : { ...current, [destination]: text });
          }
        }
        notify(caught instanceof Error ? caught.message : 'The message could not be sent.');
      }
    } finally { if (sending.current === operation) sending.current = null; }
  };

  const pickAttachment = async (multiple = false) => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || uploading || busy || creatingRef.current || !attachmentTypes.length) return;
    setUploading(true); setUploadError(null);
    const origin = threadIdRef.current;
    const uploadingAccount = getAuthToken();
    const abort = new AbortController(); uploadController.current = abort;
    try {
      const result = await DocumentPicker.getDocumentAsync({ type: attachmentTypes, copyToCacheDirectory: true, multiple });
      if (!mounted.current || abort.signal.aborted || uploadingAccount !== getAuthToken() || liveController.current !== controller) return;
      if (result.canceled) return;
      const existingCount = (files[origin] || []).length;
      const remainingSlots = Math.max(0, 4 - existingCount);
      if (remainingSlots <= 0) throw new Error('You can attach up to four files per message.');
      const selectedAssets = result.assets.slice(0, remainingSlots);
      const encodedAssets: { name: string; mimeType: string; base64: string }[] = [];
      for (const file of selectedAssets) {
        const base64 = await readPickedAttachment(file);
        if (abort.signal.aborted) return;
        encodedAssets.push({ name: file.name, mimeType: inferredMime(file.name, file.mimeType), base64 });
      }
      if (uploadingAccount !== getAuthToken()) throw new Error('Your account changed. Choose the file again in the intended conversation.');
      let thread = controller.getSnapshot().activeThread;
      if (origin === '__new') {
        if (thread) throw new Error('The conversation changed. Choose the file again in the intended chat.');
        await controller.newConversation();
        thread = controller.getSnapshot().activeThread;
      } else if (thread?.thread_id !== origin) {
        throw new Error('The conversation changed. Choose the file again in the intended chat.');
      }
      if (!thread || thread.state !== 'active') throw new Error('Open an active conversation before attaching a file.');
      const uploadThreadId = thread.thread_id;
      if (uploadingAccount !== getAuthToken()) throw new Error('Your account changed. Choose the file again in the intended conversation.');
      if (origin === '__new') setDrafts(current => ({ ...current, [uploadThreadId]: current.__new || '', __new: '' }));
      if ((files[thread.thread_id] || []).length + encodedAssets.length > 4) throw new Error('You can attach up to four files per message.');
      const uploadedBatch = multiple
        ? await uploadAllChatAttachments(encodedAssets.map(item => ({
            threadId: uploadThreadId, filename: item.name, mimeType: item.mimeType,
            base64: item.base64, rightsAcknowledged: true as const, signal: abort.signal,
          })))
        : [await uploadChatAttachment({
            threadId: uploadThreadId, filename: encodedAssets[0].name, mimeType: encodedAssets[0].mimeType,
            base64: encodedAssets[0].base64, rightsAcknowledged: true, signal: abort.signal,
          })];
      if (!mounted.current || abort.signal.aborted || uploadingAccount !== getAuthToken()) return;
      setFiles(current => ({ ...current, [uploadThreadId]: [...(current[uploadThreadId] || []), ...uploadedBatch] }));
      input.current?.focus();
    } catch (caught) {
      if (mounted.current && !abort.signal.aborted) setUploadError(caught instanceof Error ? caught.message : 'This file could not be attached.');
    } finally {
      if (uploadController.current === abort) { uploadController.current = null; if (mounted.current) setUploading(false); }
    }
  };

  const removeAttachment = (file: UploadedFile) => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || !state.activeThread) return;
    const origin = state.activeThread.thread_id;
    const removingAccount = getAuthToken();
    run(async () => {
      await deleteChatAttachment(file.attachmentRef, origin);
      if (removingAccount !== getAuthToken() || liveController.current !== controller) return;
      setFiles(current => ({ ...current, [origin]: (current[origin] || []).filter(item => item.attachmentRef !== file.attachmentRef) }));
    });
  };

  const manageAction = async (action: 'rename' | 'archive' | 'delete' | 'export') => {
    if (accountToken !== getAuthToken() || liveController.current !== controller || !manage || mutationBusy) return;
    setMutationBusy(true); setDialogError(null);
    const managingAccount = getAuthToken();
    const current = () => mounted.current && managingAccount === getAuthToken() && liveController.current === controller;
    try {
      if (controller.getSnapshot().activeThread?.thread_id !== manage.thread.thread_id) await controller.openConversation(manage.thread.thread_id);
      if (!current()) return;
      const selected = controller.getSnapshot();
      if (selected.activeThread?.thread_id !== manage.thread.thread_id) throw new Error('This conversation could not be opened. Refresh and try again.');
      if (selected.pending && action !== 'export' && action !== 'delete') throw new Error('Finish or stop the reply before changing this conversation.');
      if (action === 'rename') await controller.rename(renameTitle.trim());
      else if (action === 'archive') await controller.archive(manage.thread.state !== 'archived');
      else if (action === 'export') {
        const document = await controller.exportConversation(exportFormat);
        if (managingAccount !== getAuthToken()) throw new Error('Your account changed. Open the conversation again to export it.');
        await saveChatExport(document);
        notify(Platform.OS === 'web' ? 'Conversation download started.' : 'Conversation export prepared.');
      }
      else {
        await controller.remove();
        if (!current()) return;
        const removed = manage.thread.thread_id;
        setDrafts(current => { const next = { ...current }; delete next[removed]; return next; });
        setFiles(current => { const next = { ...current }; delete next[removed]; return next; });
      }
      if (!current()) return;
      setManage(null);
      if (action !== 'export') await controller.refreshThreads({ query: query.trim(), includeArchived: archived });
    } catch (caught) { if (current()) setDialogError(caught instanceof Error ? caught.message : 'This conversation could not be updated.'); }
    finally { if (current()) setMutationBusy(false); }
  };

  const sidebar = <View style={[s.sidebar, compact && s.mobileSidebar]}>
    <View style={s.between}><View style={s.row}><View style={s.brandMark}><Ionicons name="sparkles-outline" size={20} color={C.primaryHover} /></View><Text style={s.brand}>Jeeves</Text></View>
      {compact && <IconButton icon="close-outline" label="Close conversations" onPress={() => setSidebarOpen(false)} />}</View>
    <Button icon="add-outline" label={creating ? 'Creating…' : 'New conversation'} primary disabled={busy || uploading || loading || creating}
      onPress={() => run(createConversation)} />
    <View style={s.searchBox}><Ionicons name="search-outline" size={17} color={C.textDim} />
      <TextInput ref={searchInput} value={query} onChangeText={setQuery} placeholder="Search conversations" placeholderTextColor={C.textDim}
        accessibilityLabel="Search conversation titles" style={s.search} maxLength={200} autoCapitalize="none" autoCorrect={false} />
      {!!query && <IconButton icon="close-outline" label="Clear search" onPress={() => setQuery('')} />}</View>
    <View style={s.tabs}>{['Chats', 'Archived'].map((label, index) => <TouchableOpacity key={label} accessibilityRole="tab"
      accessibilityState={{ selected: archived === !!index }} onPress={() => setArchived(!!index)} style={[s.tab, archived === !!index && s.activeTab]}>
      <Text style={[s.tabText, archived === !!index && s.selectedText]}>{label}</Text></TouchableOpacity>)}</View>
    <ScrollView style={s.threadList} contentContainerStyle={s.threadListContent} keyboardShouldPersistTaps="handled">
      {!state.ready && <ActivityIndicator color={C.primaryHover} />}
      {state.ready && !threadGroups.length && <Text style={s.muted}>{query ? 'No matching conversations.' : archived ? 'No archived conversations.' : 'Your conversations will appear here.'}</Text>}
      {threadGroups.map(group => <View key={group.title}><Text style={s.groupLabel}>{group.title}</Text>{group.threads.map(thread =>
        <View key={thread.thread_id} style={[s.thread, thread.thread_id === state.activeThread?.thread_id && s.selectedThread]}>
          <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Open ${thread.title}`}
            accessibilityState={{ selected: thread.thread_id === state.activeThread?.thread_id, disabled: busy || uploading || loading || creating }}
            disabled={busy || uploading || loading || creating} style={s.threadMain} onPress={() => { setSidebarOpen(false); run(() => controller.openConversation(thread.thread_id)); }}>
            <Text numberOfLines={2} style={s.threadTitle}>{thread.title || 'Untitled conversation'}</Text>
            <Text style={s.threadDate}>{new Date(thread.updated_at).toLocaleDateString([], { month: 'short', day: 'numeric' })}</Text>
          </TouchableOpacity>
          <IconButton icon="ellipsis-horizontal" label={`Options for ${thread.title}`} disabled={busy || uploading || loading || creating}
            onPress={() => { setManage({ thread, action: 'menu' }); setDialogError(null); }} />
        </View>)}</View>)}
      {state.hasMoreThreads && <Button label="Load more" onPress={() => run(() => controller.refreshThreads({ query: query.trim(), includeArchived: archived, loadMore: true }))} />}
    </ScrollView>
    <View style={s.between}><IconButton icon="home-outline" label="Return home" onPress={() => router.replace('/product')} /><Text style={s.sidebarFooter}>Conversation history</Text>
      <IconButton icon="refresh-outline" label="Refresh conversations" disabled={busy} onPress={() => run(() => controller.refreshThreads({ query: query.trim(), includeArchived: archived }))} /></View>
  </View>;

  return <SafeAreaView style={s.root}>
    <KeyboardAvoidingView style={s.workspace} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      {!compact && sidebar}
      <View style={s.main}>
        <View onLayout={event => setHeaderHeight(Math.ceil(event.nativeEvent.layout.height))}>
        <View style={[s.header, compact && s.compactHeader]}>
          {compact && <IconButton icon="menu-outline" label="Open conversations" onPress={() => setSidebarOpen(true)} />}
          <View style={s.headerTitles}><Text numberOfLines={1} style={s.headerTitle}>{state.activeThread?.title || 'New conversation'}</Text>
            {!narrow && <Text style={s.muted}>{state.activeThread?.state === 'archived' ? 'Archived conversation' : 'Think, build, and learn together'}</Text>}</View>
          <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Choose model. ${selectedModel?.label || 'No model selected'}`}
            onPress={() => setModelsOpen(true)} style={s.modelButton}>
            <View style={[s.dot, !modelReady && s.unavailableDot]} />
            <Text numberOfLines={1} style={s.modelLabel}>{selectedModel?.label || 'Choose a model'}</Text>
            <Ionicons name="chevron-down-outline" size={14} color={C.textMuted} />
          </TouchableOpacity>
          {state.activeThread && !narrow && <IconButton icon="ellipsis-horizontal" label="Conversation options" disabled={busy}
            onPress={() => { setManage({ thread: state.activeThread!, action: 'menu' }); setDialogError(null); }} />}
        </View>
        <JeevesRuntimeStatus readiness={readiness} refresh={refreshChatConnection} readinessError={readinessError?.message} observedAt={readinessObservedAt} />
        <View style={[s.companionToggle, { flexDirection: 'row', flexWrap: 'wrap' }]}>
          <MiniButton icon="book-outline" label="Project notes" disabled={!accountToken || state.error?.kind === 'authorization'} onPress={() => setNotesOpenedAt(notesEpoch)} />
          <MiniButton icon="sparkles-outline" label={companionOpen ? 'Hide companion' : 'Show companion'} onPress={() => setCompanionOpen(open => !open)} /></View>
        </View>
        {companionOpen && <ScrollView style={[s.companionDock, { top: headerHeight + 8, bottom: composerHeight + 12 }, compact && s.companionDockCompact]} keyboardShouldPersistTaps="handled">
          <DragonCompanionPanel draft={draft}
            lastUserText={messages.slice().reverse().find(message => message.author_type === 'user')?.content || undefined}
            academy={dragonAcademy.view} telemetry={dragonAcademy.telemetry} />
        </ScrollView>}
        <DragonDemoPlayer demo={dragonAcademy.demo} onClose={dragonAcademy.closeDemo} />
        {companionOpen && !!dragonAcademy.error && <Text accessibilityRole="alert" style={s.errorText}>{dragonAcademy.error}</Text>}
        {state.error && <View style={s.alert} accessibilityRole={state.error.kind === 'cancelled' ? undefined : 'alert'}><View style={s.row}>
          <Ionicons name={state.error.kind === 'cancelled' ? 'stop-circle-outline' : 'alert-circle-outline'} size={20} color={state.error.kind === 'cancelled' ? C.textMuted : C.warning} />
          <Text style={s.alertText}>{state.error.message}</Text>
          <IconButton icon="close-outline" label="Dismiss error" onPress={controller.dismissError} /></View>
          <Text selectable style={s.muted}>{state.error.code}{state.error.requestId ? ` · request ${state.error.requestId}` : ''}</Text>
          <View style={s.row}>{state.error.retryable && <MiniButton icon="refresh-outline" label="Try again" disabled={busy}
            onPress={() => run(async () => {
              await controller.reconnect();
            })} />}
            {state.error.kind === 'conflict' && <MiniButton icon="refresh-outline" label="Refresh conversation" disabled={busy}
              onPress={() => run(controller.refreshConversation)} />}
            {state.error.kind === 'unavailable' && <MiniButton icon="options-outline" label="Choose model" onPress={() => setModelsOpen(true)} />}</View>
        </View>}
        {state.notice && <View style={s.alert} accessibilityLiveRegion="polite"><View style={s.row}><Text style={s.alertText}>{state.notice}</Text>
          <IconButton icon="close-outline" label="Dismiss notice" onPress={controller.dismissNotice} /></View></View>}
        {loading ? <View style={s.loading}><ActivityIndicator color={C.primaryHover} /><Text style={s.muted}>{state.ready ? 'Opening conversation…' : 'Opening your conversations…'}</Text></View> :
          <ScrollView ref={scroll} style={s.scroll} contentContainerStyle={[s.messagesContent, !compact && companionOpen && s.messagesWithCompanion, compact && s.compactContent]}
            keyboardShouldPersistTaps="handled" keyboardDismissMode="interactive" scrollEventThrottle={100}
            onScroll={event => { const { layoutMeasurement, contentOffset, contentSize } = event.nativeEvent;
              nearBottom.current = layoutMeasurement.height + contentOffset.y >= contentSize.height - 100;
              if (nearBottom.current) setNewBelow(false);
            }} onContentSizeChange={() => { if (nearBottom.current) scroll.current?.scrollToEnd({ animated: false }); }}>
            {!messages.length && !pending ? <View style={s.empty}>
              <View style={s.heroIcon}><Ionicons name="sparkles-outline" size={30} color={C.primaryHover} /></View>
              <View style={{ gap: 12 }}><Text accessibilityRole="header" style={s.heroTitle}>What are we working on?</Text>
                <Text style={s.heroDetail}>Bring a question, an idea, or something you’re stuck on. We’ll take it from there.</Text></View>
              <View style={s.suggestions}>{STARTERS.map(starter => <TouchableOpacity key={starter.title} accessibilityRole="button"
                accessibilityLabel={starter.title} style={s.suggestion} onPress={() => { setDraft(starter.prompt); input.current?.focus(); }}>
                <Ionicons name={starter.icon} size={22} color={C.primaryHover} /><View style={{ gap: 6 }}>
                  <Text style={s.suggestionTitle}>{starter.title}</Text><Text style={s.suggestionDetail}>{starter.detail}</Text></View>
              </TouchableOpacity>)}</View>
            </View> : <View style={s.messagesColumn}>
              {messages.map(message => <MessageCard key={message.message_id} message={message} busy={busy || !!state.pending || state.activeThread?.state !== 'active'}
                notify={notify} edit={controller.edit} regenerate={controller.regenerate}
                onUseMemory={reference => { void selectMemory(reference); }}
                memorySelectionDisabled={selectingMemory || loading || !accountDraftsReady || memoryReferences.length >= 8}
                cooperation={state.reviewedAnswer?.messageId === message.message_id ? state.reviewedAnswer.summary : undefined}
                reviewStopped={state.reviewedAnswer?.messageId === message.message_id && state.reviewedAnswer.stopped} />)}
              {pending?.kind === 'chat' && !messages.some(message => message.author_type === 'user' && message.idempotency_key === pending.idempotencyKey) &&
                <View style={[s.message, s.userMessage]}><Text style={s.messageAuthor}>You</Text><Text selectable style={s.userText}>{pending.message}</Text></View>}
              {pending && <View style={[s.message, s.assistantMessage]}>
                <View style={s.row}><View style={s.avatar}><Ionicons name="sparkles-outline" size={14} color={C.primaryHover} /></View><Text style={s.messageAuthor}>Jeeves</Text></View>
                {!!pending.streamText && <MessageContent text={pending.streamText} notify={notify} streaming={busy} />}
                {pending.cooperation && <ChatCooperationDetails summary={pending.cooperation} />}
                {busy && <View style={s.thinking}><ActivityIndicator size="small" color={C.primaryHover} /><Text style={s.muted}>
                  {state.status === 'cancelling' ? 'Stop requested; waiting for confirmation…' : state.status === 'reconnecting' ? 'Reconnecting to the saved turn…' : pending.streamText ? 'Writing the provisional answer…' : chatProgressLabel(pending.state)}
                </Text></View>}
                {!busy && <View style={s.messageActions}><Text style={s.muted}>Saved turn; final outcome not confirmed</Text>
                  <MiniButton icon="cloud-download-outline" label="Check saved turn" onPress={() => run(controller.reconnect)} />
                  {!pending.stopRequested && <MiniButton icon="refresh-outline" label="Resume saved turn" onPress={() => run(controller.retry)} />}
                  <MiniButton icon="stop-circle-outline" label={pending.stopRequested ? 'Retry Stop' : 'Stop reply'} onPress={() => run(controller.cancel)} /></View>}
              </View>}
            </View>}
          </ScrollView>}
        {newBelow && <TouchableOpacity accessibilityRole="button" accessibilityLabel="Scroll to latest message" onPress={() => scrollToBottom()} style={s.jump}>
          <Ionicons name="arrow-down-outline" size={16} color={C.text} /><Text style={s.miniText}>Latest message</Text></TouchableOpacity>}
        <View style={[s.composerArea, compact && s.compactContent]} onLayout={event => setComposerHeight(Math.ceil(event.nativeEvent.layout.height))}><View style={s.composerColumn}>
          {state.activeThread?.state === 'archived' ? <View style={s.alert}><Text style={s.alertText}>Restore this conversation to continue chatting.</Text>
            <Button icon="arrow-undo-outline" label="Restore conversation" onPress={() => run(() => controller.archive(false))} /></View> : <>
            {!busy && !loading && !pending && !modelReady && <View style={s.alert}>
              <Text accessibilityLiveRegion="polite" style={s.alertText}>{readinessError?.message || (readiness && !readiness.available ? chatReadinessMessage(readiness) : readiness?.available && !modelReady && state.models.some(model => model.available && model.selectable) ? 'The AI engine is ready, but the selected model is unavailable or belongs to a previous configuration. Choose a ready model explicitly; your draft and any saved turn are preserved.' : readiness?.models.readiness?.message || observedModel?.readiness.message) || 'A ready model and conversation storage are required. Your draft is preserved while you finish setup.'}</Text>
              <View style={s.row}><MiniButton icon="refresh-outline" label="Check readiness & models" onPress={() => run(refreshChatConnection)} /><MiniButton icon="settings-outline" label="Finish AI setup" onPress={() => router.push('/setup' as never)} /><MiniButton icon="hardware-chip-outline" label="Choose model" onPress={() => setModelsOpen(true)} /></View>
            </View>}
            {!!uploadError && <View style={s.row}><Text style={[s.errorText, { flex: 1 }]} accessibilityRole="alert">{uploadError}</Text><IconButton icon="close-outline" label="Dismiss file error" onPress={() => setUploadError(null)} /></View>}
            <View style={[s.composer, focused && s.focusedComposer]}>
              {!!attached.length && <View style={s.files}>{attached.map(file => <View key={file.attachmentRef} style={s.file}>
                <Ionicons name="document-outline" size={17} color={C.primaryHover} /><Text numberOfLines={1} style={s.fileName}>{file.filename}</Text>
                <Text style={s.fileSize}>{Math.max(1, Math.ceil(file.sizeBytes / 1024))} KB</Text>
                <IconButton icon="close-outline" label={`Remove ${file.filename}`} disabled={busy} onPress={() => removeAttachment(file)} />
              </View>)}</View>}
              <TextInput ref={input} value={draft} onChangeText={setDraft} multiline maxLength={MAX_MESSAGE_LENGTH}
                editable={accountDraftsReady}
                placeholder={busy ? 'Your next message…' : 'Message Jeeves…'} placeholderTextColor={C.textDim}
                accessibilityLabel="Message Jeeves" style={s.composerInput} onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
                onKeyPress={event => { if (Platform.OS !== 'web') return;
                  const key = event.nativeEvent as unknown as KeyboardEvent;
                  if (key.key === 'Enter' && !key.shiftKey && !key.isComposing && !key.altKey && canSend) { event.preventDefault(); void send(); }
                }} />
              <View style={s.between}><View style={s.row}>
                <IconButton icon="attach-outline" label="Attach a file" disabled={busy || loading || creating || uploading || attached.length >= 4 || !state.ready}
                  onPress={() => { setConsentChecked(false); setAttachmentConsent(true); }} />
                <MiniButton icon="cloud-upload-outline" label="Upload all files" disabled={busy || loading || creating || uploading || attached.length >= 4 || !state.ready}
                  onPress={() => { setConsentChecked(false); setAttachmentConsent(true); }} />
                <MiniButton icon="folder-open-outline" label="Conversation files" disabled={busy || loading || creating}
                  onPress={() => setFiletreeOpen(true)} />
                {uploading ? <View style={s.row}><ActivityIndicator size="small" color={C.primaryHover} /><Text style={s.muted}>Attaching…</Text>
                  <MiniButton icon="close-outline" label="Cancel" onPress={() => uploadController.current?.abort()} /></View> :
                  <Text style={s.muted}>{draft.length > 30000 ? `${draft.length.toLocaleString()} / ${MAX_MESSAGE_LENGTH.toLocaleString()}` : attached.length ? `${attached.length} / 4 files` : 'Ask anything'}</Text>}
              </View>
                {busy ? <TouchableOpacity accessibilityRole="button" accessibilityLabel="Stop generating" accessibilityState={{ disabled: state.status === 'cancelling' }}
                  disabled={state.status === 'cancelling'} style={[s.sendButton, s.stopButton]} onPress={() => run(controller.cancel)}><Ionicons name="stop" size={17} color={C.text} /></TouchableOpacity> :
                  <TouchableOpacity accessibilityRole="button" accessibilityLabel="Send message" accessibilityState={{ disabled: !canSend }}
                    disabled={!canSend} onPress={() => { void send(); }} style={[s.sendButton, !canSend && s.disabled]}><Ionicons name="arrow-up-outline" size={23} color={C.text} /></TouchableOpacity>}
              </View>
            </View>
            {!!memoryReferences.length && <View style={{ gap: 5 }}><Text style={s.muted}>{memoryReferences.length} / 8 saved memories selected for this message. The server checks their current ownership and validity again when you send.</Text>
              {memoryReferences.map(reference => <View key={reference.namespace + ':' + reference.memory_id} style={s.row}>
                <Text selectable style={[s.muted, { flexShrink: 1 }]}>{reference.namespace} · {reference.memory_id}</Text>
                <MiniButton icon="close-outline" label="Remove selected memory" disabled={busy || !!pending || selectingMemory}
                  onPress={() => setSelectedMemories(current => ({ ...current, [threadId]: (current[threadId] || []).filter(value => value.memory_id !== reference.memory_id || value.namespace !== reference.namespace) }))} />
              </View>)}
            </View>}
            {selectingMemory && <Text accessibilityLiveRegion="polite" style={s.muted}>Checking the saved memory’s current ownership and status…</Text>}
            <ChatMemoryControl enabled={rememberVerifiedReplies} change={setRememberVerifiedReplies}
              disabled={!!pending || busy || loading || creating || !accountDraftsReady} available={state.ready && modelReady} />
            <ChatResponseReviewControl enabled={reviewResponse} change={setReviewResponse} disabled={busy || loading} available={reviewAvailable} answerTokenLimit={answerTokenLimit}
              policy={reviewPolicy} changePolicy={setReviewPolicy} models={readiness?.models.models ?? []} mainModel={observedModel}
              fieldError={reviewFieldError} changeFieldError={setReviewFieldError} issues={reviewIssues}
              refreshModels={refreshChatConnection} />
            <WorkflowTemplatePicker surface="chat" contextKey={workflowContextKey} disabled={!workflowDraftReady}
              unavailableReason={workflowUnavailableReason} onApply={applyWorkflowTemplate} />
            <Text style={s.composerHint}>{pending && !busy ? pending.stopRequested ? 'Stop intent is saved. Check the same turn or explicitly retry Stop; Resume will not resubmit it.' : 'Check the saved turn, explicitly resume it, or open another conversation. Its original request stays unchanged.' : reviewResponse && !reviewAvailable ? 'Response review is unavailable. Refresh readiness or turn off review to continue.' : !reviewBudgetReady ? reviewFieldError || reviewIssues[0] || 'Review the response settings before sending.' : busy ? 'You can draft your next message while Jeeves replies.' : modelReady ? Platform.OS === 'web' ? 'Enter to send · Shift + Enter for a new line' : 'Check important information.' : 'Configure the only local Jeeves model before starting chat.'}</Text>
          </>}
        </View></View>
      </View>
    </KeyboardAvoidingView>
    {compact && sidebarOpen && <Modal visible animationType="slide" onRequestClose={() => setSidebarOpen(false)}>
      <SafeAreaView style={s.root}>{sidebar}</SafeAreaView></Modal>}
    {notesOpenedAt === notesEpoch && !!accountToken && state.error?.kind !== 'authorization' &&
      <Dialog title="Project notes" close={() => setNotesOpenedAt(null)}>
        <ProjectNotesPanel epoch={notesEpoch} />
      </Dialog>}
    {modelsOpen && <Dialog title="Choose a model" close={() => setModelsOpen(false)}>
      <Text style={s.dialogBody}>Jeeves permits exactly one local primary model. Multimodal inputs are advisory evidence only; remote providers, verifiers and other models cannot generate this chat. Resuming a saved turn preserves its original model identity.</Text>
      <ScrollView style={s.dialogScroll} contentContainerStyle={s.modelList} keyboardShouldPersistTaps="handled">
        {!jeevesModels.length && <Text style={s.dialogBody}>The local Jeeves model is not available. Hosted and advisory models cannot answer this chat.</Text>}
        {!localOnlyCatalog && state.models.length > 0 && <Text accessibilityRole="alert" style={s.dialogBody}>The engine model inventory is not exclusively local Jeeves. Chat is blocked until configuration is corrected.</Text>}
        {jeevesModels.map(model => <TouchableOpacity key={model.id} accessibilityRole="button"
          accessibilityLabel={`${model.label}. ${model.selectable && model.available ? 'Ready' : model.readiness?.message || 'Unavailable'}`}
          accessibilityState={{ selected: model.id === state.selectedModelId, disabled: !localOnlyCatalog || !model.active || !model.selectable || !model.available || busy }}
          disabled={!localOnlyCatalog || !model.active || !model.selectable || !model.available || busy} style={[s.modelItem, model.id === state.selectedModelId && s.selectedModel]}
          onPress={() => { controller.selectModel(model.id); setOutputTokens(null); setModelsOpen(false); input.current?.focus(); }}>
          <View style={s.between}><Text style={s.modelName}>{model.label}</Text>
            <Text style={[s.badge, (!model.selectable || !model.available) && s.unavailableBadge]}>{model.selectable && model.available ? 'Ready' : 'Unavailable'}</Text>
            {model.id === state.selectedModelId && <Ionicons name="checkmark-circle" size={19} color={C.primaryHover} />}</View>
          <Text style={s.modelDetails}>{model.selectable && model.available ? model.credential_free ? 'Runs locally' : 'Connected model' : model.readiness?.message || 'This model is not ready to use.'}</Text>
          <ChatModelCapabilities modelFamily={model.model_family} capabilities={model.capabilities} contextWindow={model.context_window} outputLimit={model.max_output_tokens} activation={model.activation} tokenizer={model.tokenizer} limitsSource={model.limits_source} runtimeFacts={model} />
        </TouchableOpacity>)}
      </ScrollView>
      {selectedModel && <View style={{ gap: 8 }}><Text style={s.dialogBody}>Shared answer token budget · {answerTokenLimit.toLocaleString()}</Text><View style={[s.row, { flexWrap: 'wrap' }]}>{[128, 256, 512, 1024, 2048, 4096].filter(value => value <= (selectedModel.max_output_tokens ?? 0)).map(value => <MiniButton key={value} icon={answerTokenLimit === value ? 'checkmark-circle-outline' : 'ellipse-outline'} label={value.toLocaleString()} disabled={busy} onPress={() => setOutputTokens(value)} />)}</View></View>}
      <Button icon="refresh-outline" label="Refresh models" disabled={busy} onPress={() => run(refreshChatConnection)} />
    </Dialog>}
    {manage && <Dialog title={manage.action === 'rename' ? 'Rename conversation' : manage.action === 'delete' ? 'Delete conversation?' : manage.action === 'export' ? 'Export conversation' : 'Conversation options'} close={() => { if (!mutationBusy) setManage(null); }}>
      {manage.action === 'menu' ? <>
        <Text numberOfLines={3} style={s.dialogBody}>{manage.thread.title}</Text>
        <Button icon="create-outline" label="Rename" onPress={() => { setRenameTitle(manage.thread.title); setManage({ ...manage, action: 'rename' }); }} />
        <Button icon={manage.thread.state === 'archived' ? 'arrow-undo-outline' : 'archive-outline'}
          label={manage.thread.state === 'archived' ? 'Restore conversation' : 'Archive conversation'} disabled={mutationBusy}
          onPress={() => { void manageAction('archive'); }} />
        <Button icon="download-outline" label="Export conversation" onPress={() => { setExportFormat('markdown'); setManage({ ...manage, action: 'export' }); }} />
        <Button icon="trash-outline" label="Delete conversation" danger onPress={() => setManage({ ...manage, action: 'delete' })} />
      </> : manage.action === 'rename' ? <>
        <TextInput value={renameTitle} onChangeText={setRenameTitle} maxLength={200} autoFocus accessibilityLabel="Conversation title"
          style={s.input} editable={!mutationBusy} onSubmitEditing={() => { if (renameTitle.trim()) void manageAction('rename'); }} />
        <View style={s.dialogActions}><Button label="Cancel" disabled={mutationBusy} onPress={() => setManage(null)} />
          <Button label={mutationBusy ? 'Saving…' : 'Save'} primary disabled={mutationBusy || !renameTitle.trim()} onPress={() => { void manageAction('rename'); }} /></View>
      </> : manage.action === 'export' ? <>
        <Text style={s.dialogBody}>Download this conversation as a readable document or a JSON file.</Text>
        <View style={s.tabs}>{(['markdown', 'json'] as const).map(format => <TouchableOpacity key={format} accessibilityRole="radio"
          accessibilityState={{ selected: exportFormat === format, disabled: mutationBusy }} disabled={mutationBusy}
          onPress={() => setExportFormat(format)} style={[s.tab, exportFormat === format && s.activeTab]}>
          <Text style={[s.tabText, exportFormat === format && s.selectedText]}>{format === 'markdown' ? 'Markdown (.md)' : 'JSON (.json)'}</Text>
        </TouchableOpacity>)}</View>
        <View style={s.dialogActions}><Button label="Cancel" disabled={mutationBusy} onPress={() => setManage(null)} />
          <Button icon="download-outline" label={mutationBusy ? 'Preparing…' : Platform.OS === 'web' ? 'Download' : 'Save or share'} primary
            disabled={mutationBusy} onPress={() => { void manageAction('export'); }} /></View>
      </> : <>
        <Text style={s.dialogBody}>“{manage.thread.title}” and its messages will be deleted. Any pending reply must stop before deletion is confirmed. Saved memories and files keep their separate retention. This cannot be undone.</Text>
        <View style={s.dialogActions}><Button label="Keep conversation" disabled={mutationBusy} onPress={() => setManage(null)} />
          <Button icon="trash-outline" label={mutationBusy ? 'Deleting…' : 'Delete'} danger disabled={mutationBusy} onPress={() => { void manageAction('delete'); }} /></View>
      </>}
      {dialogError && <Text accessibilityRole="alert" style={s.errorText}>{dialogError}</Text>}
    </Dialog>}
    {attachmentConsent && <Dialog title="Attach a file" close={() => setAttachmentConsent(false)}>
      {checkingAttachments ? <View style={s.thinking}><ActivityIndicator size="small" color={C.primaryHover} /><Text style={s.muted}>Checking available file types…</Text></View> : <>
        {capabilitiesError && <Text style={s.errorText} accessibilityRole="alert">{capabilitiesError}</Text>}
        {!!attachmentTypes.length && <>
          <Text style={s.dialogBody}>Attach a supported file. Up to four files per message, 5 MB each.</Text>
          <Text style={s.dialogBody}>Text{attachmentTypes.includes('application/pdf') ? ' and PDF' : ''} content can be read.{attachmentTypes.some(type => type.startsWith('image/')) || attachmentTypes.includes('audio/wav') ? ' Images and audio are validated as files; this chat does not describe images or transcribe audio.' : ''}</Text>
        </>}
      </>}
      <TouchableOpacity accessibilityRole="checkbox" accessibilityState={{ checked: consentChecked }} onPress={() => setConsentChecked(value => !value)} style={s.checkbox}>
        <View style={[s.checkboxBox, consentChecked && s.checkedBox]}>{consentChecked && <Ionicons name="checkmark" size={17} color={C.text} />}</View>
        <Text style={s.checkboxText}>I have permission to use this file in this conversation.</Text>
      </TouchableOpacity>
      <View style={s.dialogActions}><Button label="Cancel" onPress={() => setAttachmentConsent(false)} />
        <Button icon="document-outline" label="Choose file" disabled={!consentChecked || checkingAttachments || !attachmentTypes.length}
          onPress={() => { setAttachmentConsent(false); void pickAttachment(false); }} />
        <Button icon="cloud-upload-outline" label="Upload all files" primary disabled={!consentChecked || checkingAttachments || !attachmentTypes.length}
          onPress={() => { setAttachmentConsent(false); void pickAttachment(true); }} /></View>
    </Dialog>}
    {filetreeOpen && <Dialog title="Conversation files" close={() => setFiletreeOpen(false)}>
      <Text style={s.dialogBody}>Files actually attached to this conversation and its next message. Open a file group to read its authorized metadata and text preview.</Text>
      <ScrollView style={s.dialogScroll} contentContainerStyle={s.modelList} keyboardShouldPersistTaps="handled">
        {!!attached.length && <View style={s.modelItem}>
          <Text style={s.modelName}>Next message · {attached.length} staged files</Text>
          {attached.map(file => <View key={file.attachmentRef} style={{ gap: 6 }}>
            <View style={s.between}><Text selectable style={s.modelName}>{file.filename}</Text><Text style={s.badge}>{Math.max(1, Math.ceil(file.sizeBytes / 1024))} KB</Text></View>
            <Text style={s.modelDetails}>{file.mimeType} · expires {new Date(file.expiresAt).toLocaleString()}</Text>
            {!!file.preview && <Text selectable numberOfLines={8} style={s.muted}>{file.preview}</Text>}
          </View>)}
        </View>}
        {attachedMessages.slice(-50).map(message => <View key={message.message_id} style={s.modelItem}>
          <Text numberOfLines={2} style={s.modelName}>{message.content || 'Attached files'}</Text>
          <Text style={s.modelDetails}>{new Date(message.created_at).toLocaleString()}</Text>
          <ChatAttachments references={message.attachment_refs.filter(reference => reference.startsWith('chat-attachment://'))} threadId={message.thread_id} />
        </View>)}
        {!attached.length && !attachedMessages.length && <Text style={s.muted}>No files are attached to this conversation. Use Attach a file to choose a supported file and acknowledge permission.</Text>}
        {attachedMessages.length > 50 && <Text style={s.muted}>Showing the latest 50 file groups. Earlier attachments remain available beside their original messages.</Text>}
      </ScrollView>
      <Text style={s.dialogBody}>This view shows server metadata and previews. Full conversation export is available from Conversation options; attachment bytes are excluded.</Text>
      <View style={s.dialogActions}><Button label="Close" onPress={() => setFiletreeOpen(false)} /></View>
    </Dialog>}
    {!!toast && <View pointerEvents="none" style={s.toast} accessibilityLiveRegion="polite"><Text style={s.toastText}>{toast}</Text></View>}
  </SafeAreaView>;
}
