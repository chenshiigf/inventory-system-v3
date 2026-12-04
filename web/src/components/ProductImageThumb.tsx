import { PictureOutlined } from "@ant-design/icons";
import { Image } from "antd";
import { getProductImageUrl } from "@/lib/formatters";

interface ProductImageThumbProps {
  imagePath: string | null | undefined;
  alt: string;
  size?: number;
  preview?: boolean;
}

export default function ProductImageThumb({
  imagePath,
  alt,
  size = 48,
  preview = true,
}: ProductImageThumbProps) {
  const url = getProductImageUrl(imagePath);

  if (!url) {
    return (
      <span
        className="product-image-empty"
        style={{ width: size, height: size }}
        aria-label="暂无图片"
      >
        <PictureOutlined />
      </span>
    );
  }

  return (
    <Image
      src={url}
      alt={alt}
      width={size}
      height={size}
      preview={preview}
      loading="lazy"
      style={{ objectFit: "contain", borderRadius: 5, background: "#f7f8fa" }}
    />
  );
}
