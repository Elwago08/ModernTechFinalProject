const imageInput = document.querySelector("[data-image-preview-input]");
const imagePreview = document.querySelector("[data-image-preview]");
const supportedImageTypes = new Set([
  "image/gif",
  "image/jpeg",
  "image/png",
  "image/webp",
]);

if (imageInput instanceof HTMLInputElement && imagePreview instanceof HTMLImageElement) {
  let previewUrl = null;

  const clearPreview = () => {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
      previewUrl = null;
    }
    imagePreview.hidden = true;
    imagePreview.removeAttribute("src");
  };

  imageInput.addEventListener("change", () => {
    clearPreview();
    const selectedFile = imageInput.files && imageInput.files[0];
    if (!selectedFile || !supportedImageTypes.has(selectedFile.type)) {
      return;
    }

    previewUrl = URL.createObjectURL(selectedFile);
    imagePreview.src = previewUrl;
    imagePreview.hidden = false;
  });

  imagePreview.addEventListener("error", clearPreview);
  window.addEventListener("pagehide", () => {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
    }
  });
}
