import re
import sys
from pathlib import Path

import pandas as pd

from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.timezone import localtime, make_aware, now
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.models import Base, Categoria, Fornecedor, Ncm, Oferta, Opera, Pedido, Rede


def _resolver_caminho(caminho):
    arquivo = Path(str(caminho).strip().strip('"'))
    if not arquivo.is_absolute():
        arquivo = Path.cwd() / arquivo
    if not arquivo.exists():
        raise FileNotFoundError(f"Arquivo nao encontrado: {arquivo}")
    return arquivo


def _valor_linha(row, *nomes):
    for nome in nomes:
        if nome in row and pd.notna(row[nome]):
            return row[nome]
    return None


def _texto(valor):
    if valor is None or pd.isna(valor):
        return ""
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    return str(valor).strip()


def _valor_em_linha(row):
    texto = _texto(_valor_linha(row, "EmLinha", "Em linha", "Em Linha", "em_linha", "EMLINHA"))
    return texto or None


def _numero(valor, padrao=0):
    if valor is None or pd.isna(valor):
        return padrao
    return float(valor)


def _precos_diferentes(preco_atual, preco_novo):
    if preco_atual is None or preco_novo is None:
        return preco_atual != preco_novo
    return round(float(preco_atual), 4) != round(float(preco_novo), 4)


def _pasta_local_pedidos():
    if getattr(sys, "frozen", False):
        raiz = Path(sys.executable).resolve().parent
    else:
        raiz = Path(settings.BASE_DIR)

    pasta = raiz / "local_pedidos"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _proximo_numero_pedido(pasta):
    controle = pasta / "sequencia_pedidos.txt"
    atual = 0

    if controle.exists():
        try:
            atual = int(controle.read_text(encoding="utf-8").strip() or "0")
        except ValueError:
            atual = 0

    for arquivo in pasta.glob("pedido_*.xlsx"):
        encontrado = re.search(r"pedido_(\d+)\.xlsx$", arquivo.name)
        if encontrado:
            atual = max(atual, int(encontrado.group(1)))

    proximo = atual + 1
    controle.write_text(str(proximo), encoding="utf-8")
    return proximo


def _formatar_data(valor, incluir_hora=False):
    if not valor:
        return ""
    if hasattr(valor, "tzinfo"):
        if valor.tzinfo is not None:
            valor = localtime(valor)
        return valor.strftime("%d/%m/%Y %H:%M" if incluir_hora else "%d/%m/%Y")
    return valor.strftime("%d/%m/%Y")


def _salvar_planilha_pedido(caminho, chave_pedido, numero_pedido, data_pedido, data_entrega, cliente, fornecedor, itens, quantidade_total, valor_total):
    resumo = pd.DataFrame(
        [
            {
                "chave_pedido": chave_pedido,
                "numero_pedido": numero_pedido,
                "data_pedido": _formatar_data(data_pedido, incluir_hora=True),
                "data_prevista_entrega": _formatar_data(data_entrega),
                "cliente": cliente,
                "fornecedor": fornecedor,
                "quantidade_total": quantidade_total,
                "valor_total": round(valor_total, 2),
            }
        ]
    )
    itens_df = pd.DataFrame(itens)

    with pd.ExcelWriter(caminho, engine="openpyxl") as writer:
        resumo.to_excel(writer, sheet_name="Resumo", index=False)
        itens_df.to_excel(writer, sheet_name="Itens", index=False)


def _salvar_pdf_pedido(caminho, chave_pedido, data_pedido, data_entrega, cliente, fornecedor, itens):
    styles = getSampleStyleSheet()
    normal = styles["Normal"]
    titulo = styles["Title"]
    subtitulo = styles["Heading2"]

    doc = SimpleDocTemplate(
        str(caminho),
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )

    elementos = [
        Paragraph("RECIBO DE PEDIDO", titulo),
        Spacer(1, 8),
        Paragraph(f"<b>No. do Pedido:</b> {chave_pedido}", normal),
        Paragraph(f"<b>Data do Pedido:</b> {_formatar_data(data_pedido, incluir_hora=True)}", normal),
        Spacer(1, 10),
        Paragraph(
            "Este documento confirma a realizacao de uma transacao comercial entre as partes identificadas abaixo.",
            normal,
        ),
        Spacer(1, 8),
        Paragraph(f"<b>Cliente:</b> {cliente or '____________________________________________'}", normal),
        Paragraph(f"<b>Fornecedor:</b> {fornecedor or '________________________________________'}", normal),
        Spacer(1, 12),
        Paragraph("Itens do Pedido", subtitulo),
    ]

    dados_tabela = [["Produto", "EAN", "Quantidade", "Preco", "Subtotal"]]
    for item in itens:
        dados_tabela.append(
            [
                Paragraph(item["descricao"] or "-", normal),
                item["ean"],
                str(item["quantidade"]),
                f"R$ {item['preco']:.2f}",
                f"R$ {item['subtotal']:.2f}",
            ]
        )

    tabela = Table(dados_tabela, colWidths=[58 * mm, 34 * mm, 24 * mm, 28 * mm, 30 * mm], repeatRows=1)
    tabela.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf0f5")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#18212b")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#b8c4cf")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elementos.append(tabela)
    elementos.extend(
        [
            Spacer(1, 14),
            Paragraph("Prazo de Entrega", subtitulo),
            Paragraph(
                "O fornecedor compromete-se a realizar a entrega dos produtos descritos neste recibo ate a data indicada abaixo.",
                normal,
            ),
            Paragraph(f"<b>Data prevista de entrega:</b> {_formatar_data(data_entrega) or '____ / ____ / ______'}", normal),
            Spacer(1, 12),
            Paragraph("O presente recibo serve como registro do pedido e confirmacao das condicoes descritas acima.", normal),
            Spacer(1, 18),
            Paragraph("Confirmacao das Partes", subtitulo),
            Spacer(1, 18),
            Table(
                [
                    ["__________________________________", "__________________________________"],
                    ["Assinatura do Cliente", "Assinatura do Fornecedor"],
                ],
                colWidths=[82 * mm, 82 * mm],
                style=[
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("FONTNAME", (0, 1), (-1, 1), "Helvetica"),
                    ("FONTSIZE", (0, 1), (-1, 1), 9),
                ],
            ),
            Spacer(1, 12),
            Paragraph("<b>Data da confirmacao:</b> ____ / ____ / ______", normal),
        ]
    )

    doc.build(elementos)


def importar_fornecedor_rede(caminho_fornecedor, caminho_rede):
    arquivo_fornecedor = _resolver_caminho(caminho_fornecedor)
    arquivo_rede = _resolver_caminho(caminho_rede)

    df_fon = pd.read_excel(arquivo_fornecedor)
    df_rede = pd.read_excel(arquivo_rede)

    df_fon.columns = df_fon.columns.str.strip()
    df_rede.columns = df_rede.columns.str.strip()

    df_fon = df_fon.drop_duplicates(subset=["EAN"])
    df_rede = df_rede.drop_duplicates(subset=["EAN"])

    categorias = list(Categoria.objects.order_by("categoria"))
    if not categorias:
        categorias = [
            Categoria.objects.create(
                categoria=1001,
                desc_categoria="Categoria demonstracao",
                mark_categoria=10,
                prioridade="Media",
            )
        ]

    fornecedores_importados = 0
    bases_importadas = 0
    redes_importadas = 0
    sem_fornecedor = 0

    for indice, row in df_fon.iterrows():
        ean = _texto(_valor_linha(row, "EAN"))
        if not ean:
            continue

        ncm_valor = _texto(_valor_linha(row, "NCM"))
        descricao = _texto(_valor_linha(row, "Descricao", "Descrição", "DescriÃ§Ã£o"))
        preco = _numero(
            _valor_linha(
                row,
                "Preco Medio Atacado (R$)",
                "Preço Médio Atacado (R$)",
                "PreÃ§o MÃ©dio Atacado (R$)",
            )
        )
        embalagem = int(_numero(_valor_linha(row, "Qtde Caixa"), 1) or 1)
        categoria_obj = categorias[indice % len(categorias)]
        fornecedor_defaults = {
            "ncm": ncm_valor,
            "descricao_f": descricao,
            "preco_venda_embalagem_f": preco,
            "embalagem_f": embalagem,
            "preco_unitario_f": preco / embalagem if embalagem else None,
            "estoque_f": 100,
            "industria": "Industria demonstracao",
            "marca": "Marca demonstracao",
        }
        em_linha_fornecedor = _valor_em_linha(row)
        if em_linha_fornecedor is not None:
            fornecedor_defaults["em_linha"] = em_linha_fornecedor

        fornecedor, _ = Fornecedor.objects.update_or_create(
            ean=ean,
            defaults=fornecedor_defaults,
        )
        fornecedores_importados += 1

        Ncm.objects.update_or_create(
            ncm=ncm_valor,
            defaults={
                "descricao_n": "Descricao demonstracao",
                "tributo_n": 2.5,
            },
        )

        base_existente = Base.objects.filter(ean=fornecedor).first()
        preco_anterior = base_existente.preco_anterior_base if base_existente else None

        if base_existente and _precos_diferentes(base_existente.preco_venda_embalagem_f, preco):
            preco_anterior = base_existente.preco_venda_embalagem_f

        Base.objects.update_or_create(
            ean=fornecedor,
            defaults={
                "ncm": ncm_valor,
                "sku_f": ncm_valor,
                "descricao_f": descricao,
                "categoria": categoria_obj,
                "industria": "Industria demonstracao",
                "marca": "Marca demonstracao",
                "preco_custo_embalagem_f": preco * 0.8,
                "preco_venda_embalagem_f": preco,
                "preco_anterior_base": preco_anterior,
                "embalagem_f": embalagem,
                "preco_unitario_f": preco / embalagem if embalagem else None,
                "estoque_f": 100,
                "data_ultima_atualizacao": now(),
            },
        )
        bases_importadas += 1

    for _, row in df_rede.iterrows():
        ean = _texto(_valor_linha(row, "EAN"))
        if not ean:
            continue

        try:
            fornecedor = Fornecedor.objects.get(ean=ean)
        except Fornecedor.DoesNotExist:
            sem_fornecedor += 1
            continue

        rede_defaults = {
            "descricao_r": _texto(_valor_linha(row, "Descricao", "Descrição", "DescriÃ§Ã£o")),
            "sku_r": _texto(_valor_linha(row, "NCM")),
            "preco_venda_r": _numero(
                _valor_linha(
                    row,
                    "Preco Medio Atacado (R$)",
                    "Preço Médio Atacado (R$)",
                    "PreÃ§o MÃ©dio Atacado (R$)",
                )
            ),
            "contrato_r": _numero(_valor_linha(row, "Dif %")),
            "preco_ultima_compra": _numero(_valor_linha(row, "COMPRA")),
        }
        em_linha_rede = _valor_em_linha(row)
        if em_linha_rede is not None:
            rede_defaults["em_linha"] = em_linha_rede

        Rede.objects.update_or_create(
            ean=fornecedor,
            defaults=rede_defaults,
        )
        redes_importadas += 1

    return {
        "mensagem": "Planilhas importadas com sucesso.",
        "fornecedores_importados": fornecedores_importados,
        "bases_importadas": bases_importadas,
        "redes_importadas": redes_importadas,
        "redes_ignoradas_sem_fornecedor": sem_fornecedor,
        "arquivo_fornecedor": str(arquivo_fornecedor),
        "arquivo_rede": str(arquivo_rede),
    }


def gerar_ofertas_validas(taxa=0.2, qtd_ped=None):
    bases = Base.objects.all()

    ofertas_criadas = 0
    produtos_validos = []
    ignorados = {
        "sem_cadastro_completo": 0,
        "estoque_insuficiente": 0,
        "dados_invalidos": 0,
        "fora_da_taxa": 0,
    }

    for base in bases:
        try:
            rede = Rede.objects.get(ean=base.ean)
            opera = Opera.objects.get(categoria=base.categoria)
            ncm = Ncm.objects.get(ncm=base.ncm)
        except (Rede.DoesNotExist, Opera.DoesNotExist, Ncm.DoesNotExist):
            ignorados["sem_cadastro_completo"] += 1
            continue

        if qtd_ped is not None and base.estoque_f is not None and base.estoque_f < qtd_ped:
            ignorados["estoque_insuficiente"] += 1
            continue

        valor_produto = base.preco_venda_embalagem_f
        preco_rede = rede.preco_venda_r
        embalagem = base.embalagem_f

        if valor_produto is None or preco_rede in [None, 0] or embalagem in [None, 0]:
            ignorados["dados_invalidos"] += 1
            continue

        tributo = (opera.total_opera or 0) + (ncm.tributo_n or 0)
        preco_oferta = valor_produto * (1 + tributo / 100)
        diferenca_percentual = abs((preco_oferta / preco_rede) - 1)
        desconto_valor = preco_rede - preco_oferta

        if diferenca_percentual > taxa:
            ignorados["fora_da_taxa"] += 1
            continue

        Oferta.objects.update_or_create(
            ean=base,
            defaults={
                "sku_f": base.sku_f,
                "sku_r": rede.sku_r,
                "descricao_r": rede.descricao_r,
                "preco_embalagem_oferta": preco_oferta,
                "preco_unitario_oferta": preco_oferta / embalagem,
                "embalagem_f": embalagem,
            },
        )

        produtos_validos.append(
            {
                "id": ofertas_criadas + 1,
                "ean": base.ean.ean,
                "sku_f": base.sku_f,
                "sku_r": rede.sku_r,
                "descricao": rede.descricao_r or base.descricao_f,
                "quantidade_disponivel": base.estoque_f or 0,
                "taxa_produto_percentual": round(tributo, 2),
                "preco_rede": round(preco_rede, 2),
                "preco_oferta": round(preco_oferta, 2),
                "desconto_valor": round(desconto_valor, 2),
                "diferenca_percentual": round(diferenca_percentual * 100, 2),
            }
        )
        ofertas_criadas += 1

    return {
        "mensagem": "Produtos validos adicionados em Oferta.",
        "ofertas_criadas_ou_atualizadas": ofertas_criadas,
        "produtos_analisados": bases.count(),
        "produtos_validos": produtos_validos,
        "ignorados": ignorados,
    }


def criar_pedido(itens, data_pedido, cliente="", fornecedor="", data_entrega=""):
    if not itens:
        raise ValueError("Selecione pelo menos um item para criar o pedido.")

    data = parse_datetime(data_pedido) if data_pedido else None
    if data is not None and data.tzinfo is None:
        data = make_aware(data)
    entrega = parse_date(data_entrega) if data_entrega else None
    cliente = _texto(cliente)
    fornecedor = _texto(fornecedor)

    pedidos_criados = []
    quantidade_total = 0
    valor_total = 0
    pasta = _pasta_local_pedidos()
    numero_pedido = _proximo_numero_pedido(pasta)
    chave_pedido = f"PED-{numero_pedido:06d}"

    with transaction.atomic():
        for item in itens:
            ean = _texto(item.get("ean"))
            try:
                quantidade = int(item.get("quantidade") or 0)
            except (TypeError, ValueError):
                quantidade = 0

            if not ean or quantidade <= 0:
                continue

            rede = Rede.objects.get(ean_id=ean)
            oferta = Oferta.objects.get(ean_id=ean)
            preco = oferta.preco_embalagem_oferta or 0
            subtotal = preco * quantidade

            pedido = Pedido.objects.create(
                data_ped=data,
                ean=rede,
                sku_r=oferta.sku_r,
                sku_f=oferta.sku_f,
                descricao_r=oferta.descricao_r,
                preco_tab=preco,
                qnt_ped=quantidade,
                subtotal_ped=subtotal,
                valortotal_ped=subtotal,
                qntt_ped=quantidade,
            )

            quantidade_total += quantidade
            valor_total += subtotal
            pedidos_criados.append(
                {
                    "num_ped": pedido.num_ped,
                    "ean": ean,
                    "descricao": pedido.descricao_r,
                    "quantidade": quantidade,
                    "preco": round(preco, 2),
                    "subtotal": round(subtotal, 2),
                    "sku_r": pedido.sku_r,
                    "sku_f": pedido.sku_f,
                }
            )

        if not pedidos_criados:
            raise ValueError("Nenhum item valido foi informado para o pedido.")

        caminho_planilha = pasta / f"pedido_{numero_pedido:06d}.xlsx"
        caminho_pdf = pasta / f"pedido_{numero_pedido:06d}.pdf"
        _salvar_planilha_pedido(
            caminho_planilha,
            chave_pedido,
            numero_pedido,
            data,
            entrega,
            cliente,
            fornecedor,
            pedidos_criados,
            quantidade_total,
            valor_total,
        )
        _salvar_pdf_pedido(caminho_pdf, chave_pedido, data, entrega, cliente, fornecedor, pedidos_criados)

    return {
        "mensagem": "Pedido gravado com sucesso.",
        "chave_pedido": chave_pedido,
        "numero_pedido": numero_pedido,
        "linhas_criadas": len(pedidos_criados),
        "quantidade_total": quantidade_total,
        "valor_total": round(valor_total, 2),
        "planilha": str(caminho_planilha),
        "pdf": str(caminho_pdf),
        "pedidos": pedidos_criados,
    }
