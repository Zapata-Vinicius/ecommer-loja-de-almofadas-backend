from dataclasses import dataclass
from datetime import UTC, datetime
import html
from zoneinfo import ZoneInfo

SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")


@dataclass(frozen=True)
class RenderedEmail:
    template_name: str
    subject: str
    html: str
    text: str
    action_url: str | None = None


@dataclass(frozen=True)
class OrderItemEmailSnapshot:
    product_name: str
    sku: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class OrderEmailSnapshot:
    order_id: str
    short_code: str
    customer_name: str
    customer_email: str
    subtotal_cents: int
    shipping_cents: int
    total_cents: int
    created_at: datetime
    paid_at: datetime | None
    shipping_carrier: str | None
    shipping_service_name: str | None
    items: tuple[OrderItemEmailSnapshot, ...]
    needs_review: bool = False


def format_brl(cents: int) -> str:
    negative = cents < 0
    abs_cents = abs(int(cents))
    reais, centavos = divmod(abs_cents, 100)
    reais_str = f"{reais:,}".replace(",", ".")
    prefix = "-R$ " if negative else "R$ "
    return f"{prefix}{reais_str},{centavos:02d}"


def format_datetime_br(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    local_dt = aware.astimezone(SAO_PAULO_TZ)
    return local_dt.strftime("%d/%m/%Y às %H:%M")


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _wrap_html(title: str, body_html: str) -> str:
    return (
        "<!DOCTYPE html>"
        '<html lang="pt-BR">'
        "<head>"
        '<meta charset="utf-8">'
        f"<title>{_esc(title)}</title>"
        "</head>"
        '<body style="margin:0;padding:24px;background-color:#f8f5f1;font-family:Arial,Helvetica,sans-serif;color:#2b2520;">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:12px;padding:32px;border:1px solid #e7dfd5;">'
        '<p style="margin:0 0 16px 0;font-size:13px;letter-spacing:0.08em;text-transform:uppercase;color:#8c6b53;">Encantos do Lar</p>'
        f"{body_html}"
        '<hr style="border:none;border-top:1px solid #eee5dc;margin:28px 0 16px 0;">'
        '<p style="margin:0;font-size:12px;color:#7c7067;">Este é um e-mail automático. Caso não reconheça esta solicitação, entre em contato com nossa equipe.</p>'
        "</div>"
        "</body>"
        "</html>"
    )


def _render_items_html(items: tuple[OrderItemEmailSnapshot, ...]) -> str:
    if not items:
        return ""
    rows = []
    for item in items:
        line_total = format_brl(item.unit_price_cents * item.quantity)
        rows.append(
            "<tr>"
            f'<td style="padding:8px 0;border-bottom:1px solid #f0e8df;">'
            f"<strong>{_esc(item.product_name)}</strong>"
            f'<div style="font-size:12px;color:#7c7067;">SKU: {_esc(item.sku)} &middot; Qtd: {item.quantity}</div>'
            "</td>"
            f'<td style="padding:8px 0;border-bottom:1px solid #f0e8df;text-align:right;white-space:nowrap;">{_esc(line_total)}</td>'
            "</tr>"
        )
    return (
        '<table style="width:100%;border-collapse:collapse;margin:16px 0;">'
        + "".join(rows)
        + "</table>"
    )


def _render_items_text(items: tuple[OrderItemEmailSnapshot, ...]) -> str:
    if not items:
        return ""
    lines = ["Itens do pedido:"]
    for item in items:
        line_total = format_brl(item.unit_price_cents * item.quantity)
        lines.append(f"- {item.product_name} (SKU: {item.sku}) x{item.quantity} — {line_total}")
    return "\n".join(lines)


def render_account_verification_email(
    *,
    user_name: str,
    verification_url: str,
    expire_hours: int,
) -> RenderedEmail:
    subject = "Confirme seu e-mail para ativar sua conta"
    safe_name = _esc(user_name)
    safe_url = _esc(verification_url)
    body_html = (
        f'<h1 style="margin:0 0 16px 0;font-size:22px;color:#2b2520;">Olá, {safe_name}!</h1>'
        "<p style=\"margin:0 0 16px 0;line-height:1.6;\">"
        "Obrigado por criar sua conta na nossa loja de almofadas. Para concluir seu cadastro e realizar pedidos, confirme seu endereço de e-mail clicando no botão abaixo:"
        "</p>"
        '<p style="margin:24px 0;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#8c6b53;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Confirmar e-mail</a>'
        "</p>"
        f'<p style="margin:0 0 12px 0;font-size:14px;color:#5a5048;">Este link é válido por {int(expire_hours)} horas e pode ser usado apenas uma vez.</p>'
        f'<p style="margin:0;font-size:12px;color:#7c7067;word-break:break-all;">Se o botão não funcionar, copie e cole este link no navegador:<br>{safe_url}</p>'
    )
    text = (
        f"Olá, {user_name}!\n\n"
        "Obrigado por criar sua conta na nossa loja de almofadas.\n"
        "Para concluir seu cadastro e realizar pedidos, confirme seu e-mail acessando o link abaixo:\n\n"
        f"{verification_url}\n\n"
        f"Este link é válido por {int(expire_hours)} horas e pode ser usado apenas uma vez.\n"
    )
    return RenderedEmail(
        template_name="account_verification",
        subject=subject,
        html=_wrap_html(subject, body_html),
        text=text,
        action_url=verification_url,
    )


def render_password_reset_email(
    *,
    user_name: str,
    reset_url: str,
    expire_minutes: int,
) -> RenderedEmail:
    subject = "Redefinição de senha da sua conta"
    safe_name = _esc(user_name)
    safe_url = _esc(reset_url)
    minutes = int(expire_minutes)
    body_html = (
        f'<h1 style="margin:0 0 16px 0;font-size:22px;color:#2b2520;">Olá, {safe_name}!</h1>'
        '<p style="margin:0 0 16px 0;line-height:1.6;">'
        "Recebemos uma solicitação para redefinir a senha da sua conta na nossa loja de almofadas. "
        "Para cadastrar uma nova senha, clique no botão abaixo:"
        "</p>"
        '<p style="margin:24px 0;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#8c6b53;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Redefinir senha</a>'
        "</p>"
        f'<p style="margin:0 0 12px 0;font-size:14px;color:#5a5048;">Este link é válido por {minutes} minutos e pode ser usado apenas uma vez.</p>'
        '<p style="margin:0 0 12px 0;font-size:14px;color:#5a5048;">Se você não solicitou a redefinição de senha, pode ignorar este e-mail com segurança — sua senha permanecerá inalterada.</p>'
        f'<p style="margin:0;font-size:12px;color:#7c7067;word-break:break-all;">Se o botão não funcionar, copie e cole este link no navegador:<br>{safe_url}</p>'
    )
    text = (
        f"Olá, {user_name}!\n\n"
        "Recebemos uma solicitação para redefinir a senha da sua conta na nossa loja de almofadas.\n"
        "Para cadastrar uma nova senha, acesse o link abaixo:\n\n"
        f"{reset_url}\n\n"
        f"Este link é válido por {minutes} minutos e pode ser usado apenas uma vez.\n"
        "Se você não solicitou a redefinição de senha, pode ignorar este e-mail com segurança — sua senha permanecerá inalterada.\n"
    )
    return RenderedEmail(
        template_name="password_reset",
        subject=subject,
        html=_wrap_html(subject, body_html),
        text=text,
        action_url=reset_url,
    )


def render_order_paid_email(
    *,
    order: OrderEmailSnapshot,
    order_url: str,
) -> RenderedEmail:
    subject = f"Pagamento confirmado — Pedido #{order.short_code}"
    safe_name = _esc(order.customer_name)
    safe_code = _esc(order.short_code)
    safe_url = _esc(order_url)
    progress = (
        "Nossa equipe está analisando o pedido."
        if order.needs_review else "Seu pedido já entrou em produção."
    )
    paid_date = format_datetime_br(order.paid_at or order.created_at)
    subtotal = format_brl(order.subtotal_cents)
    shipping = format_brl(order.shipping_cents)
    total = format_brl(order.total_cents)

    body_html = (
        f'<h1 style="margin:0 0 16px 0;font-size:22px;color:#2b2520;">Pagamento confirmado!</h1>'
        f'<p style="margin:0 0 16px 0;line-height:1.6;">Olá, {safe_name}. Recebemos o pagamento do seu pedido <strong>#{safe_code}</strong> em {_esc(paid_date)} (horário de Brasília). {progress}</p>'
        f"{_render_items_html(order.items)}"
        '<div style="background:#faf7f3;border-radius:8px;padding:14px 16px;margin:16px 0;font-size:14px;">'
        f'<p style="margin:4px 0;">Subtotal: <strong>{_esc(subtotal)}</strong></p>'
        f'<p style="margin:4px 0;">Frete: <strong>{_esc(shipping)}</strong></p>'
        f'<p style="margin:8px 0 0 0;font-size:16px;">Total pago: <strong>{_esc(total)}</strong></p>'
        "</div>"
        '<p style="margin:24px 0 0 0;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#8c6b53;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Acompanhar pedido</a>'
        "</p>"
    )
    text = (
        f"Olá, {order.customer_name}!\n\n"
        f"Recebemos o pagamento do seu pedido #{order.short_code} em {paid_date} (horário de Brasília). {progress}\n\n"
        f"{_render_items_text(order.items)}\n\n"
        f"Subtotal: {subtotal}\n"
        f"Frete: {shipping}\n"
        f"Total pago: {total}\n\n"
        f"Acompanhe seu pedido em: {order_url}\n"
    )
    return RenderedEmail(
        template_name="order_paid",
        subject=subject,
        html=_wrap_html(subject, body_html),
        text=text,
        action_url=order_url,
    )


def render_order_shipped_email(
    *,
    order: OrderEmailSnapshot,
    tracking_code: str,
    tracking_carrier: str | None,
    order_url: str,
) -> RenderedEmail:
    subject = f"Seu pedido #{order.short_code} foi enviado!"
    safe_name = _esc(order.customer_name)
    safe_code = _esc(order.short_code)
    safe_tracking = _esc(tracking_code)
    carrier_display = tracking_carrier or order.shipping_carrier or order.shipping_service_name or "Transportadora"
    safe_carrier = _esc(carrier_display)
    safe_url = _esc(order_url)

    body_html = (
        f'<h1 style="margin:0 0 16px 0;font-size:22px;color:#2b2520;">Seu pedido está a caminho!</h1>'
        f'<p style="margin:0 0 16px 0;line-height:1.6;">Olá, {safe_name}. O pedido <strong>#{safe_code}</strong> foi despachado e já pode ser acompanhado.</p>'
        '<div style="background:#faf7f3;border-radius:8px;padding:14px 16px;margin:16px 0;font-size:14px;">'
        f'<p style="margin:4px 0;">Transportadora: <strong>{safe_carrier}</strong></p>'
        f'<p style="margin:4px 0;">Código de rastreio: <strong>{safe_tracking}</strong></p>'
        "</div>"
        f"{_render_items_html(order.items)}"
        '<p style="margin:24px 0 0 0;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#8c6b53;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Ver detalhes do pedido</a>'
        "</p>"
    )
    text = (
        f"Olá, {order.customer_name}!\n\n"
        f"O seu pedido #{order.short_code} foi enviado.\n"
        f"Transportadora: {carrier_display}\n"
        f"Código de rastreio: {tracking_code}\n\n"
        f"{_render_items_text(order.items)}\n\n"
        f"Acompanhe seu pedido em: {order_url}\n"
    )
    return RenderedEmail(
        template_name="order_shipped",
        subject=subject,
        html=_wrap_html(subject, body_html),
        text=text,
        action_url=order_url,
    )


def render_order_refunded_email(
    *,
    order: OrderEmailSnapshot,
    order_url: str,
    refunded_at: datetime | None = None,
) -> RenderedEmail:
    subject = f"Estorno confirmado — Pedido #{order.short_code}"
    safe_name = _esc(order.customer_name)
    safe_code = _esc(order.short_code)
    safe_url = _esc(order_url)
    total = format_brl(order.total_cents)
    refund_date = format_datetime_br(refunded_at or datetime.now(UTC))

    body_html = (
        f'<h1 style="margin:0 0 16px 0;font-size:22px;color:#2b2520;">Estorno confirmado</h1>'
        f'<p style="margin:0 0 16px 0;line-height:1.6;">Olá, {safe_name}. Confirmamos o estorno do pedido <strong>#{safe_code}</strong> em {_esc(refund_date)} (horário de Brasília).</p>'
        '<div style="background:#faf7f3;border-radius:8px;padding:14px 16px;margin:16px 0;font-size:14px;">'
        f'<p style="margin:4px 0;">Valor estornado: <strong>{_esc(total)}</strong></p>'
        '<p style="margin:6px 0 0 0;color:#5a5048;">O prazo de crédito na fatura ou conta depende do meio de pagamento utilizado.</p>'
        "</div>"
        '<p style="margin:24px 0 0 0;">'
        f'<a href="{safe_url}" style="display:inline-block;padding:12px 24px;background-color:#8c6b53;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:bold;">Ver detalhes do pedido</a>'
        "</p>"
    )
    text = (
        f"Olá, {order.customer_name}!\n\n"
        f"Confirmamos o estorno do seu pedido #{order.short_code} em {refund_date} (horário de Brasília).\n"
        f"Valor estornado: {total}\n"
        "O prazo de crédito na fatura ou conta depende do meio de pagamento utilizado.\n\n"
        f"Detalhes do pedido: {order_url}\n"
    )
    return RenderedEmail(
        template_name="order_refunded",
        subject=subject,
        html=_wrap_html(subject, body_html),
        text=text,
        action_url=order_url,
    )
