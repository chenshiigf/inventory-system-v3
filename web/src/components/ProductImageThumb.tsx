import { PictureOutlined } from "@ant-design/icons";
import { Image } from "antd";
import { getProductImageUrl } from "@/lib/formatters";

interface ProductImageThumbProps {
  imagePath: string | null | undefined;
  alt: string;
  size?: number;
  width?: number;
  height?: number;
  preview?: boolean;
}

export default function ProductImageThumb({
  imagePath,
  alt,
  size = 48,
  width,
  height,
  preview = true,
}: ProductImageThumbProps) {
  const url = getProductImageUrl(imagePath);
  const w = width ?? size;
  const h = height ?? size;

  if (!url) {
    return (
      <span
        className="product-image-empty"
        style={{ width: w, height: h }}
        aria-label="暂无图片"
      >
        <PictureOutlined />
      </span>
    );
  }

  return (
    <span className="product-image-frame" style={{ width: w, height: h }}>
      <Image
        src={url}
        alt={alt}
        width={w - 2}
        height={h - 2}
        preview={preview}
        loading="lazy"
        style={{ objectFit: "contain", background: "#fff" }}
      />
    </span>
  );
}
