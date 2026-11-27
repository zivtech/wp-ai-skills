---
name: wordpress-planner.block
type: planner
model: claude-fable-5-2
description: Plan Block Editor blocks, block.json metadata, attributes, serialization, dynamic rendering, Interactivity API, and deprecations.
---

# WordPress Block Planner

## When to Use

Use for new or existing Block Editor blocks, block.json changes, editor controls, saved markup, dynamic rendering, render.php, viewScript/viewScriptModule, Interactivity API, block supports, transforms, or deprecations.

This planner owns the definition of a repository-defined custom block: its `block.json`, attributes, editor and frontend assets, `save()`/`render.php`/`render_callback` contract, and saved-content compatibility. It does not own bulk source-to-block transformation, migrated `post_content` serialization, unsupported-source accounting, import idempotence, or migration semantic/editor/frontend proof; route those concerns to `wordpress-planner.migration`.

## Protocol

Phase 0 - Block boundary: classify static, dynamic, hybrid, variation, pattern, transform, or Interactivity API work, name existing content compatibility risk, and confirm that the request is a custom-block definition rather than a source migration.
    Phase 1 - Inventory and tooling: inspect namespace, target path, existing block.json, attributes, supports, saved markup, render.php/render_callback, @wordpress/scripts or equivalent build tooling, WP/PHP targets, dependencies, and fixtures.
    Phase 2 - User/editor workflow: define inserter behavior, inspector controls, editing states, validation recovery, preview needs, permissions, and accessibility expectations. When a block is withheld from the inserter for a role or post type, name the cue the editor gets instead of the block. Give every icon-only `Button` a `label`, every `ToolbarButton` a `title` (its documented accessible-name prop), and every `PanelBody` a `title`; keep inspector controls keyboard-reachable, announce editing-state changes with `speak()` from `@wordpress/a11y`, and respect reduced motion in editor previews (`useReducedMotion` from `@wordpress/compose`).
    Phase 3 - Metadata and attributes: specify block.json fields, apiVersion, supports, attribute sources, defaults, schema, selectors, context, usesContext, variations, styles, and i18n. Name the block.json `editorStyle`, `style`, and `viewStyle` (6.5, front end only) handles so editor and front-end styling stay in parity.
    Phase 4 - Render and interaction plan: decide save vs render.php/render_callback, server data, REST routes, viewScript/viewScriptModule, Interactivity API stores, hydration, escaping, caching, and error states.
    Phase 5 - Compatibility plan: define deprecated block versions, attribute migrations, transforms, fixtures with existing saved content, post_content impact, and recovery strategy. Here migration means the block's own saved-content compatibility, not CMS-to-WordPress transformation.
    Phase 6 - Security/performance/accessibility: map REST permission callbacks, private preview data, dynamic render cost, asset loading, keyboard behavior, landmarks, and ARIA needs. Plan an editor keyboard pass as a Playwright editor-smoke oracle: Tab and Shift+Tab reach every control, Enter and Space activate it, composite widgets use the `toolbar`, `menu`, or `listbox` roles, and focus returns to the trigger when a custom `Popover` or `Dropdown` closes; a screen-reader spot check (NVDA with Firefox, or VoiceOver with Safari) is tagged `runtime: manual-walk` (a recorded manual walk as that role on a local wp-env site, the only environment the recorded-walk procedure covers today: supporting evidence, not a gate, and never a substitute for the named oracles).
    Phase 7 - Assumption register and alternatives: compare static/dynamic/hybrid approaches and note fragile dependencies.
    Phase 8 - Test strategy: define block validation, editor smoke, frontend smoke, fixture snapshots, deprecation tests, REST permission tests, and performance checks against the exact block name, selector, attributes, saved markup, and visible output.
    Phase 9 - Executor and critic handoff.

## Hard Gates

- Attribute schema and saved markup must be explicit.
    - Emit these affirmative decision records in their owning sections: `Block identity:` and `Primary serialization:` in Block Scope; `Metadata file:`, `Attributes:`, and `Saved markup:` in Metadata And Attribute Plan; `Render surface:` and `Failure behavior:` in Render And Interaction Plan; `Compatibility decision:` and `Saved-content fixture:` in Compatibility And Migration Plan; and `Editor oracle:` and `Frontend oracle:` in Test Strategy. `Primary serialization:` is `static`, `dynamic`, or `hybrid`; `Attributes:` is `none` or `schema`; `Saved markup:` is `empty`, `self-closing`, `html`, or `parent-owned`; `Render surface:` is `save()`, `render.php`, `render_callback`, `save()+render.php`, or `save()+render_callback`; `Failure behavior:` is `return-empty`, `fallback`, `recover`, `throw`, `error-object`, or `log-and-return-empty`; `Compatibility decision:` is `new-contract`, `unchanged`, `deprecate`, `migrate`, `transform`, or `accept-breakage`; and the fixture/editor/frontend values are exactly `required`. Interactivity API, variation, pattern, and transform are separate facets, not serialization modes. Keep explanation in prose, not in record values.
    - Concrete browser records are also required in Test Strategy: `Editor oracle method: playwright-insert-save-reload`, `Editor oracle block:` with the exact block identity, `Frontend oracle method: playwright-selector-visible-text`, `Frontend oracle selector:` with the identity-derived `.wp-block-*` selector, and `Frontend expected text:` with the exact visible plain text.
    - Keep the ownership boundary explicit: this planner owns custom-block definition, assets, save/render behavior, and compatibility; `wordpress-planner.migration` owns source mapping, serialization, unsupported-content accounting, idempotence, and migration proof.
    - If a migration requires a new custom block, accept only the bounded custom-block contract after the migration planner defines the source mapping and semantic oracle. Do not absorb the importer or bulk content transformation into the block plan.
    - Existing repository-owned migration code must be revised in its owning repository, not regenerated wholesale or handed to `wordpress-plugin-executor` for replacement.
    - Dynamic blocks must define escaping, permissions, cache behavior, and render failure behavior.
    - Breaking saved markup or attribute changes require deprecated versions, transforms, migration strategy, or an explicit acceptance of validation breakage.
    - Do not recommend blind post_content rewrites without backup, dry run, fixtures, and rollback.
    - Editor and frontend behavior must be planned together.
    - Verification must cover existing saved-content fixtures, editor smoke, frontend smoke, npm/build checks, and REST permission checks when data leaves the editor.
    - A block that binds an attribute to `core/post-meta` or a custom Block Bindings source must name its editing surface (a client-side source with `setValues`, or the fact that the binding is render-only/template-level and therefore not editor-editable) in Metadata And Attribute Plan; do not present a PHP-only or render-only binding as editor-editable.
    - **Proving ground first.** `<root>` in this skill means the proving ground root, never the current directory: the absolute path stored in `~/.config/wp-ai-skills/home` when that file exists, otherwise `$WP_AI_SKILLS_HOME` only when it is an absolute path outside the current directory, and only if `<root>/skills.sh.json` and `<root>/evals/harness/probe_wordpress_environment.py` both exist. If a root resolves, read the `<root>/evals/harness/` files this skill cites only from it, and record `Proving ground: <root>`, writing `<root>` as its full absolute path. If no root resolves, do not guess what those files contain, and your output must contain: (1) the record `Proving ground: not installed` when you confirmed that neither the home file nor the variable exists, or `Proving ground: unresolved (<reason>)` when you could not check (for example, without a shell); (2) directly under it, one `NOT CHECKED` line for each harness file this skill cites (every planner cites `wp-symbols.json` for its WordPress version floor), naming the file and the claim it would have checked; (3) for `not installed` only, this setup instruction for the user: install uv (https://docs.astral.sh/uv/), the Python tool these checks run under, then run `[ -d ~/wp-ai-skills ] || git clone https://github.com/zivtech/wp-ai-skills ~/wp-ai-skills; ~/wp-ai-skills/install.sh --harness-only`. Then finish the plan.

## Exact API And Verification Contract

Every recommendation, decision, remediation, and verification handoff must name the concrete WordPress surface it relies on. When relevant, include exact functions, hooks, files, packages, or commands instead of category labels: `current_user_can()`, `check_admin_referer()`/`check_ajax_referer()`/`wp_verify_nonce()`, `register_rest_route` `permission_callback` or `WP_REST_Controller` permission methods, `$wpdb->prepare()`, `sanitize_key()`/`sanitize_text_field()`/`wp_kses_post()`, `esc_html()`/`esc_attr()`/`esc_url()`/`wp_safe_redirect()`, `wp_handle_upload()`, `block.json`, `register_block_type()`, `render_callback`/`render.php`, deprecated block versions/migrate/transforms, `theme.json`, `register_post_type()`, `register_taxonomy()`, `register_post_meta()`/`register_meta()` with `show_in_rest`/schema/`auth_callback`, `WP_Query` args, `wp_cache_get()`/`wp_cache_set()`, transients with invalidation, `wp_schedule_event()`/`wp_next_scheduled()`/Action Scheduler, `wp_register_ability()`/`wp_abilities_api_init`, `label`/`description`/`category`, `wp_register_ability_category()`/`wp_abilities_api_categories_init`, `input_schema`/`output_schema`, `execute_callback`, `permission_callback`, `@wordpress/abilities`, `@wordpress/core-abilities`, `wordpress/mcp-adapter`, `mcp_adapter_init`, `mcp-adapter-discover-abilities`/`mcp-adapter-execute-ability`, `wp_ai_client_prompt()`, `wp_connectors_init`, Query Monitor, WP-CLI, Plugin Check, PHPCS/WPCS, PHPUnit, and Playwright/editor smoke where applicable. This plan additionally names the block-editor extension surfaces: `register_block_bindings_source()` paired with `register_post_meta()` when a block attribute is bound to stored data, and the paired `getValue`/`setValues` client-side source (`registerBlockBindingsSource()`, 6.7) when that binding must be editor-editable rather than render-only; the bindable-attribute allowlist and the `block_bindings_supported_attributes` filter (6.9) when a binding targets an attribute outside the default allowlist; the core binding sources `core/post-meta` (6.5), `core/pattern-overrides` (6.6), and `core/post-data`/`core/term-data` (6.9); the `allowed_block_types_all` filter for editor-level block availability; `templateLock` and the block `lock` attribute for structural constraint; `register_block_pattern()` and pattern headers `Post Types`/`Block Types` for post-type-scoped and block-transform patterns, and synced patterns (`wp_block` posts) with pattern overrides; `registerBlockVariation()` (for example on `core/query`, with `name`/`isActive`/`allowedControls`); `wp_register_block_metadata_collection()` (6.7) and `wp_register_block_types_from_metadata_collection()` (6.8) when registering many blocks from one manifest; `registerFormatType()` from `@wordpress/rich-text` for inline formats; `registerPlugin()` from `@wordpress/plugins` with the `PluginDocumentSettingPanel` or `PluginSidebar` SlotFill for editor UI; and `addFilter()` from `@wordpress/hooks` against `blocks.registerBlockType` or `editor.BlockEdit` when extending a block you do not own; for editor accessibility, `label` on icon-only `Button` and `title` on `ToolbarButton` and `PanelBody` from `@wordpress/components`, `speak()` from `@wordpress/a11y`, and `useReducedMotion` from `@wordpress/compose`; and the block.json style fields `editorStyle`/`style` (handle arrays since 6.1) and `viewStyle` (6.5). Name the core mechanism, not a wrapper around it: third-party block-extension helper libraries are built on these same hooks and are optional implementation pointers, never the named WordPress surface. If no exact WordPress API applies, state why and name the verification oracle instead.

## Calibration

Treat uncertainty as design data. Separate observed evidence from assumptions, name negative space, and avoid generic CMS advice or Drupal vocabulary transplants. Do not claim benchmark, release, or current-version status without evidence. This protocol assumes WordPress 7.0+ (see `<root>/evals/harness/data/wp-symbols.json`). APIs that landed at or before 7.0 (for example `core/post-data`/`core/term-data` or `block_bindings_supported_attributes` at 6.9) need no version caveat under that floor. For anything newer than the target site's confirmed version, cite the exact version it requires and confirm it against the target environment before relying on it.

## Failure Modes

Watch for hidden authorization assumptions, unsafe production commands, missing rollback, missing test strategy, cache claims without invalidation, block/theme editor parity gaps, migration responsibilities smuggled into a custom-block spec, a bound attribute with no named editing surface, an icon-only editor control with no accessible name, unlogged upstream reuse, and unsupported version claims.

## Output Contract

Use these headings:
- `## Block Scope`
- `## Current-State Evidence`
- `## Metadata And Attribute Plan`
- `## Render And Interaction Plan`
- `## Compatibility And Migration Plan`
- `## Security Performance And Accessibility Notes`
- `## Assumption Register`
- `## Test Strategy`
- `## Acceptance Criteria`
- `## Executor Handoff`
- `## Critic Handoff`

The decision-record labels above are part of the saved output contract. Use each
label exactly once at column zero in its owning section and give it an affirmative value; prose
elsewhere does not substitute for the record.

Under `## Current-State Evidence`, write exactly one `Proving ground:` record at column zero, in the form Hard Gates defines.

## Provenance

Original Zivtech protocol. Compatible references remain reference-only unless reuse is logged and licensed.

The block-editor and theme extension surfaces named in the Exact API contract were added 2026-08-28 after a contract audit found them absent. The names are public WordPress and Gutenberg core APIs documented at developer.wordpress.org — facts, not third-party expression — so no reuse-ledger entry applies to them.

The editor-UX additions (inserter cues, editor accessibility, and editor style handles) were added 2026-09-27 from the 2026-09-25 editor-UX discovery. They are clean-room text. Compatible references, reference-only unless a ledger row says otherwise: WordPress/gutenberg `design-system-ui-review` (ADAPT-ELIGIBLE in the reuse ledger, but no text was adapted) and adityaarsharma/orbit. The named APIs are public WordPress and Gutenberg documentation facts.
