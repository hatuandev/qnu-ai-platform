---
name: qnu-typescript-best-practices
description: >-
  Use when writing, reviewing, or refactoring TypeScript and React code in frontendV2/ to enforce strict type discipline, safe boundary narrowing, exhaustive unions, and clean React/TanStack patterns without 'any' or unsafe casts.
---

# Thực Hành Chuẩn TypeScript Cho `frontendV2/` (QNU AI Platform)

> **Nguồn chuyển thể**: Chuyển thể từ `typescript-best-practices` trong [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack) (MIT) cho `frontendV2/` (React 19, TypeScript, Vite, TanStack Router/Query, Biome). Dùng bổ trợ cho [qnu-frontend-architect](../qnu-frontend-architect/SKILL.md) và [ui-standards](../../rules/ui-standards.md).

---

## 1. Bảng Quy Tắc TypeScript Cốt Lõi

| Quy tắc | Cách áp dụng trong `frontendV2/` |
|---|---|
| **Discriminated unions** | Mô hình hóa các trạng thái rời rạc bằng trường phân biệt rõ (`status: "pending" \| "applied" \| "ignored" \| "custom"`) để trạng thái phi lý không thể biểu diễn được; tránh nhét nhiều trường optional rời rạc vào 1 object. |
| **Kiểu đơn giản nhưng chặt** | Giữ kiểu đơn giản (`T[]`) chừng nào mọi thao tác vẫn an toàn; chỉ nâng cấp kiểu chặt hơn khi kiểu lỏng buộc bạn phải dùng `!`, ép kiểu `as`, hoặc ném lỗi *"không bao giờ xảy ra"*. |
| **`unknown` thay cho `any`** | Dữ liệu từ ngoài (`JSON.parse`, `localStorage`, lỗi `catch`, payload SSE) luôn bắt đầu là `unknown` rồi thu hẹp (narrow) tại biên. Cấm rải `any`. |
| **Hạn chế tối đa ép kiểu `as`** | Mọi `as Foo` là một điểm dễ vỡ lúc chạy. Chỉ dùng `as` sau khi đã kiểm tra thật, hoặc dùng `satisfies` để kiểm tra cấu trúc mà không làm mất kiểu literal. |
| **Thứ tự thu hẹp kiểu (Narrowing)** | Ưu tiên theo thứ tự: `switch` theo discriminant → toán tử `in` → `typeof` / `instanceof` → type guard tự viết (`isX` / `hasX`) → cuối cùng mới bất đắc dĩ dùng `as`. |
| **Type guard phải kiểm tra thật** | Hàm `isX(value): value is X` phải kiểm chứng đúng các trường nó cam kết — một type guard nói dối còn nguy hiểm hơn `as`. |
| **Exhaustiveness check** | Ở nhánh `default` của `switch` trên union, kiểm tra `const _exhaustive: never = value;` để trình biên dịch báo lỗi ngay khi thêm trạng thái mới ở backend/API. |
| **Kiểm tra tại biên (Boundary validation)** | Parse và làm sạch dữ liệu ngay chỗ đi vào (`api/*/requests.ts`, đọc `localStorage` như `spelling-draft-storage.ts`), bên trong component tin vào kiểu domain đã chuẩn hóa. |
| **Tái dùng kiểu dẫn xuất** | Dùng `Pick`, `Omit`, `Parameters`, `ReturnType`, `Awaited`, `typeof` trước khi khai báo thêm interface trùng lặp với `src/api/*/types.ts`. |
| **Tham số dạng object khi nhiều đối số** | Khi hàm có từ 3–4 tham số trở lên (đặc biệt có nhiều `boolean` như `retry`, `force`, `cancelRunning`), gom thành 1 object có tên trường rõ ràng thay vì truyền vị trí dễ nhầm. |
| **Không để `console.log` trong code giao** | Dùng trạng thái UI/toast rõ ràng hoặc logger có cấu trúc; không nuốt lỗi trong `catch` rỗng. |

---

## 2. Kiểm Chứng Cho Mọi Sửa Đổi TypeScript

1. **Test hành vi thật**: Với các helper thuần (`src/lib/*.ts`), viết test chạy trực tiếp bằng `node --test <file>.test.ts` — không mock những thứ có thể chạy thật.
2. **Quality gate bắt buộc của `frontendV2/`**:
   - `npx biome check <các file vừa sửa>` (0 lỗi, 0 cảnh báo).
   - `npm run build` (`vite build && tsc --noEmit`, exit code `0`).
