import { formatScore } from './logic.ts';

export type TokenUsage = {
  input_tokens?: number; output_tokens?: number; total_tokens?: number;
  input_tokens_details?: {
    cached_tokens?: number; cache_write_tokens?: number;
    cache_write_tokens_details?: { ttl_30m_tokens?: number; ttl_12h_tokens?: number };
  };
  output_tokens_details?: { reasoning_tokens?: number };
};

export type ReceiptAmounts = {
  cost_estimate?: string | null; local_reserved_estimate?: string;
  calculated_cost_usd?: string | null; billed_cost?: string | null;
};

export function CostBreakdown({ amounts }: { amounts: ReceiptAmounts }) {
  const dollars = (value: string | null | undefined) =>
    value == null ? 'indisponible' : `${formatScore(value)} USD`;
  return <div>
    <div>Estimation avant envoi · {dollars(amounts.cost_estimate)}</div>
    <div>Somme réservée · {dollars(amounts.local_reserved_estimate)}</div>
    <div>Coût calculé sur usage · {dollars(amounts.calculated_cost_usd)}</div>
    <div>Facturation fournisseur · {amounts.billed_cost == null ? 'non vérifiée' : dollars(amounts.billed_cost)}</div>
  </div>;
}

export function CacheUsage({ usage }: { usage?: TokenUsage | null }) {
  const input = usage?.input_tokens_details;
  const writes = input?.cache_write_tokens_details;
  return <>
    {input?.cached_tokens != null && <div>Jetons lus en cache · {input.cached_tokens}</div>}
    {input?.cache_write_tokens != null && <div>Jetons écrits en cache · {input.cache_write_tokens}</div>}
    {writes?.ttl_30m_tokens != null && <div>Dont écritures à 30 min · {writes.ttl_30m_tokens}</div>}
    {writes?.ttl_12h_tokens != null && <div>Dont écritures à 12 h · {writes.ttl_12h_tokens}</div>}
    {usage?.output_tokens_details?.reasoning_tokens != null &&
      <div>Dont jetons de raisonnement en sortie · {usage.output_tokens_details.reasoning_tokens}</div>}
  </>;
}
