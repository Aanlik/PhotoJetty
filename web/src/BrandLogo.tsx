/** PhotoJetty brand mark rendered from the user-supplied logo asset. */
export function BrandLogo({ size = 28 }: { size?: number }) {
  return (
    <img
      src={`${import.meta.env.BASE_URL}logo.png`}
      alt="PhotoJetty"
      width={size}
      height={size}
      style={{
        borderRadius: Math.round(size * 0.22),
        display: "block",
        flexShrink: 0,
        objectFit: "cover",
        background: "#ffffff",
      }}
    />
  );
}
