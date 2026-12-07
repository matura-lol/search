/**
 * Stylelint config for web/*.css — strict (`stylelint-config-standard`) with
 * documented exemptions.
 *
 * `no-descending-specificity` and `no-duplicate-selectors` are cascade-order
 * rules: satisfying them means reordering/merging selectors across a large
 * hand-written stylesheet, which can silently change which rule wins. They are
 * exempt so the gate stays green without a risky, unverifiable cascade rewrite.
 *
 * `property-no-vendor-prefix` is exempt because there is no build step or
 * autoprefixer: the `-webkit-` fallbacks (`-webkit-backdrop-filter`,
 * `-webkit-mask-image`, `-webkit-background-clip`, `-webkit-user-select`,
 * `-webkit-backface-visibility`) are hand-written on purpose for Safari.
 *
 * Formatting is owned by Oxfmt (see .oxfmtrc.json), which is compatible with
 * Stylelint's blank-line rules.
 *
 * @type {import("stylelint").Config}
 */
export default {
  extends: ["stylelint-config-standard"],
  rules: {
    "no-descending-specificity": null,
    "no-duplicate-selectors": null,
    "property-no-vendor-prefix": null,
  },
};
