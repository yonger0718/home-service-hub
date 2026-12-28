/**
 * A recorded server answer under `contracts/` at the repository root (see `merge-release-contract.ts`). Typed as
 * unknown on purpose: the specs hand these files to the parsers as the untrusted bodies they are.
 */
declare module '*.contract.json' {
  const value: unknown;
  export default value;
}
