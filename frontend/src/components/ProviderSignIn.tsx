import { useEffect, useRef, useState } from 'preact/hooks';
import { copyText } from '../platform/clipboard';
import { Icon } from './Icon';

const signInSites: Record<string, string> = {
  'agy-bin': 'Google',
  chatgpt: 'ChatGPT',
  'claude-bin': 'Claude',
  copilot: 'GitHub',
  grok: 'Grok',
  'grok-bin': 'Grok',
  'vibe-bin': 'Mistral',
};

function SignInCode({
  code,
  copied,
  onCopy,
}: {
  code: string;
  copied: boolean;
  onCopy: () => void;
}) {
  return (
    <button
      class={`provider-sign-in-code ${copied ? 'copied' : ''}`}
      type="button"
      aria-label={`Copy code ${code}`}
      onClick={onCopy}
    >
      <span class="provider-sign-in-tiles">
        {[...code].map((character, index) => (
          <span
            key={index}
            class={/\w/.test(character) ? 'provider-sign-in-tile' : ''}
            style={{ animationDelay: `${index * 35}ms` }}
          >
            {character}
          </span>
        ))}
      </span>
      <span class="provider-sign-in-copy" role="status">
        <Icon name={copied ? 'check' : 'copy'} />
        {copied ? 'Copied' : 'Copy'}
      </span>
    </button>
  );
}

function SignInReply({ site, onReply }: { site: string; onReply: (reply: string) => void }) {
  const [reply, setReply] = useState('');
  return (
    <form
      class="provider-sign-in-reply"
      onSubmit={(event) => {
        event.preventDefault();
        if (reply.trim()) onReply(reply.trim());
      }}
    >
      <input
        type="text"
        aria-label={`Code from ${site}`}
        placeholder={`Code from ${site}`}
        value={reply}
        autoComplete="off"
        spellcheck={false}
        onInput={(event) => setReply(event.currentTarget.value)}
      />
      <button class="btn primary" type="submit" disabled={!reply.trim()}>
        Finish
      </button>
    </form>
  );
}

export function ProviderSignIn({
  type,
  url,
  code,
  onReply,
}: {
  type: string;
  url: string;
  code?: string;
  onReply?: (reply: string) => Promise<boolean>;
}) {
  const site = signInSites[type] ?? type;
  const link = useRef<HTMLAnchorElement>(null);
  const [copied, setCopied] = useState(false);
  const [opened, setOpened] = useState(false);
  const [replied, setReplied] = useState(false);
  useEffect(() => link.current?.focus(), []);
  const copy = () => {
    if (!code) return;
    void copyText(code).then(
      () => setCopied(true),
      () => undefined,
    );
  };
  const waiting = opened && (!onReply || replied);
  return (
    <div class="provider-sign-in">
      {code && <SignInCode code={code} copied={copied} onCopy={copy} />}
      <a
        ref={link}
        class={`btn ${opened ? '' : 'primary'}`}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        onClick={() => {
          copy();
          setOpened(true);
        }}
      >
        {waiting && <span class="workspace-notice-spinner" aria-hidden="true" />}
        {waiting ? `Waiting for ${site}…` : `Continue on ${site}`}
        {!waiting && <Icon name="arrow-up-right" />}
      </a>
      {onReply && !replied && (
        <SignInReply
          site={site}
          onReply={(reply) => {
            setOpened(true);
            void onReply(reply).then(setReplied);
          }}
        />
      )}
    </div>
  );
}
