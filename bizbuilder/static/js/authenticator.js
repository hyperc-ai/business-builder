export async function readAuthenticatorQR(file) {
  if (!file || !["image/png", "image/jpeg", "image/webp"].includes(file.type) || file.size > 8 * 1024 * 1024)
    throw new Error("Choose a PNG, JPEG or WebP QR image up to 8 MB.");
  await import("../vendor/jsQR.js");
  const url = URL.createObjectURL(file), img = new Image();
  try {
    img.src = url;
    await img.decode();
    if (img.width * img.height > 16000000 || Math.max(img.width, img.height) > 8192)
      throw new Error("That image is too large. Crop it around the authenticator QR code.");
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 2048 / Math.max(img.width, img.height));
    canvas.width = Math.round(img.width * scale); canvas.height = Math.round(img.height * scale);
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
    const qr = globalThis.jsQR(pixels.data, pixels.width, pixels.height);
    canvas.width = canvas.height = 0;
    if (!qr) throw new Error("No QR code found. Crop the image around the QR code, or paste the setup key.");
    let setup;
    try { setup = new URL(qr.data); } catch {  }
    if (!setup || setup.protocol !== "otpauth:" || setup.host !== "totp" || !setup.searchParams.get("secret"))
      throw new Error("Choose a time-based authenticator setup QR code. HOTP and transfer QR codes are unsupported.");
    let label = "";
    try { label = decodeURIComponent(setup.pathname.slice(1)); } catch {  }
    return { value: qr.data, label: label.slice(0, 200) };
  } finally { img.src = ""; URL.revokeObjectURL(url); }
}
