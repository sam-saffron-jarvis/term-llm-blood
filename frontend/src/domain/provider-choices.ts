import type { ProviderChoice } from '../api/provider-settings';

const subscriptions: Record<string, string> = { chatgpt: 'openai', 'claude-bin': 'anthropic' };

export interface ProviderGroup {
  name: string;
  choices: [ProviderChoice, ...ProviderChoice[]];
}

export const isSubscription = ({ type }: ProviderChoice) => type in subscriptions;

export function groupProviderChoices(choices: ProviderChoice[]): ProviderGroup[] {
  const groups = new Map<string, ProviderGroup>();
  const subscriptionsFirst = [...choices].sort(
    (a, b) => Number(isSubscription(b)) - Number(isSubscription(a)),
  );
  for (const choice of subscriptionsFirst) {
    const name = subscriptions[choice.type] ?? choice.type;
    const group = groups.get(name);
    if (group) group.choices.push(choice);
    else groups.set(name, { name, choices: [choice] });
  }
  const custom = ({ choices: [first] }: ProviderGroup) => Number(first.custom);
  return [...groups.values()].sort((a, b) => custom(b) - custom(a) || a.name.localeCompare(b.name));
}
