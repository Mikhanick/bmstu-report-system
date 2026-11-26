# === Настройки отчёта ===
PDF_BUILD_DIR_NAME := build
OUTPUT_TEXSTUDIO_NAME ?= report
PDF_MAIN_FILE := report
PDF_IMAGES_DIR := images

# Цвета
GREEN = \033[32m
RED = \033[31m
YELLOW = \033[33m
BLUE = \033[34m
RESET = \033[0m


.PHONY: pdf clean pdf-synctex pdf-synctex-build lint-tex open-pdf generate-plantuml generate-flowcharts listings listings-init bibliography bibliography-force research-index research-check research-report test

# ===== PDF REPORT BUILD CONFIGURATION =====
PDF_BUILD_DIR := $(PDF_BUILD_DIR_NAME)
PDF_SRC_DIR := src
PDF_TABLES_SRC_DIR := $(PDF_SRC_DIR)/tables
PDF_IMAGES_SRC_DIR := $(PDF_SRC_DIR)/$(PDF_IMAGES_DIR)
PDF_SCRIPTS_DIR := scripts
PDF_TABLES_BUILD_DIR := $(PDF_BUILD_DIR)/tables
BIB_SCRIPT_DIR := $(PDF_SCRIPTS_DIR)/bibliography
BIB_MANUAL := $(PDF_SRC_DIR)/bibliography/manual.tex
BIB_OUTPUT := $(PDF_BUILD_DIR)/bibliography.tex
RESEARCH_PAPERS := research/papers
BIB_INCLUDE_ALL ?= 0

PDF_SRC_TEX_FILES := $(wildcard $(PDF_SRC_DIR)/*.tex)
PDF_BUILD_TEX_FILES := $(patsubst $(PDF_SRC_DIR)/%.tex,$(PDF_BUILD_DIR)/%.tex,$(PDF_SRC_TEX_FILES))

PDF_CSV_FILES := $(shell python3 $(PDF_SCRIPTS_DIR)/extract_table_names.py $(PDF_SRC_TEX_FILES))
PDF_GENERATED_TABLES := $(patsubst %,$(PDF_TABLES_BUILD_DIR)/%.tex,$(PDF_CSV_FILES))

# === Автоматическое копирование ВСЕХ изображений ===
# Все PNG/PDF файлы в src/images (включая сгенерированные PlantUML и таблицами)
SRC_IMAGE_FILES := $(wildcard $(PDF_IMAGES_SRC_DIR)/*.png) $(wildcard $(PDF_IMAGES_SRC_DIR)/*.pdf)
# Целевые пути в build/images
BUILD_IMAGE_FILES := $(addprefix $(PDF_BUILD_DIR)/$(PDF_IMAGES_DIR)/,$(notdir $(SRC_IMAGE_FILES)))
PDF_IMAGES_TARGET_DIR := $(PDF_BUILD_DIR)/$(PDF_IMAGES_DIR)

# === Автогенерация графиков === 
PDF_GRAPHIC_BASENAMES := $(sort $(shell \
	grep -h '\\includegraphics' $(PDF_SRC_TEX_FILES) 2>/dev/null | \
	sed -E 's/.*\\includegraphics(\[[^]]*\])?\{([^}]*)\}.*/\2/g' | \
	sed -E 's/\.[^.]*$$//' | \
	sort -u \
))
PDF_GRAPHIC_NAMES_TO_GENERATE := $(shell python3 $(PDF_SCRIPTS_DIR)/filter_graphic_names.py $(PDF_IMAGES_SRC_DIR) $(PDF_GRAPHIC_BASENAMES))
PDF_REQUIRED_IMAGES := $(addprefix $(PDF_IMAGES_SRC_DIR)/,$(addsuffix .pdf,$(PDF_GRAPHIC_NAMES_TO_GENERATE)))

# === PlantUML Settings ===
PLANTUML := plantuml
INKSCAPE := inkscape
PLANTUML_SOURCE_DIR := $(PDF_IMAGES_SRC_DIR)/plantuml
PLANTUML_BUILD_DIR := $(PDF_BUILD_DIR)/images/plantuml
PLANTUML_SVG_FILES := $(patsubst $(PLANTUML_SOURCE_DIR)/%.plantuml,$(PLANTUML_BUILD_DIR)/%.svg,$(wildcard $(PLANTUML_SOURCE_DIR)/*.plantuml))
PLANTUML_PDF_FILES := $(patsubst $(PLANTUML_SOURCE_DIR)/%.plantuml,$(PDF_IMAGES_SRC_DIR)/%.pdf,$(wildcard $(PLANTUML_SOURCE_DIR)/*.plantuml))

# === Flowchart Settings ===
FLOWCHART_SOURCE_DIR := $(PDF_IMAGES_SRC_DIR)/flowcharts
FLOWCHART_BUILD_DIR := $(PDF_BUILD_DIR)/images/flowcharts
FLOWCHART_SCRIPT_DIR := $(PDF_SCRIPTS_DIR)/flowchart
FLOWCHART_JSON_FILES := $(wildcard $(FLOWCHART_SOURCE_DIR)/*.json)
FLOWCHART_SVG_FILES := $(patsubst $(FLOWCHART_SOURCE_DIR)/%.json,$(FLOWCHART_BUILD_DIR)/%.svg,$(FLOWCHART_JSON_FILES))
FLOWCHART_GRAPHML_FILES := $(patsubst $(FLOWCHART_SOURCE_DIR)/%.json,$(FLOWCHART_BUILD_DIR)/%.graphml,$(FLOWCHART_JSON_FILES))
FLOWCHART_PDF_FILES := $(patsubst $(FLOWCHART_SOURCE_DIR)/%.json,$(PDF_IMAGES_SRC_DIR)/%.pdf,$(FLOWCHART_JSON_FILES))
BUILD_IMAGE_FILES += $(patsubst $(PDF_IMAGES_SRC_DIR)/%.pdf,$(PDF_IMAGES_TARGET_DIR)/%.pdf,$(FLOWCHART_PDF_FILES))
.SECONDARY: $(FLOWCHART_SVG_FILES) $(FLOWCHART_GRAPHML_FILES)

# Целевые файлы
PDF_TARGET := $(PDF_BUILD_DIR)/$(PDF_MAIN_FILE).pdf
LINT_MARKER := $(PDF_BUILD_DIR)/.linted
BIB_ARGS := --main $(PDF_SRC_DIR)/$(PDF_MAIN_FILE).tex --manual $(BIB_MANUAL) --papers $(RESEARCH_PAPERS) --output $(BIB_OUTPUT)
ifeq ($(BIB_INCLUDE_ALL),1)
BIB_ARGS += --include-all
endif

# ===== PDF REPORT BUILD RULES =====
pdf: generate-plantuml generate-flowcharts $(PDF_GENERATED_TABLES) $(PDF_TARGET)

pdf-synctex: clean
	@$(MAKE) pdf-synctex-build

# Separate target makes clean strictly precede generation even under make -j.
pdf-synctex-build: $(LINT_MARKER) $(PDF_GENERATED_TABLES) $(BUILD_IMAGE_FILES) listings bibliography
	@echo "=== Сборка PDF отчёта с synctex ==="
	@TEXINPUTS="$(abspath $(PDF_BUILD_DIR)):$(abspath $(PDF_SRC_DIR)):" pdflatex -synctex=1 \
		-output-directory=$(PDF_BUILD_DIR) \
		-interaction=batchmode \
		-include-directory=$(PDF_SRC_DIR) \
		-include-directory=$(PDF_BUILD_DIR) \
		-jobname=$$(basename $(OUTPUT_TEXSTUDIO_NAME) .tex) \
		$(PDF_SRC_DIR)/$(PDF_MAIN_FILE).tex || { \
		LOG_FILE="$(PDF_BUILD_DIR)/$$(basename $(OUTPUT_TEXSTUDIO_NAME) .tex).log"; \
		echo -e "$(RED)Ошибка компиляции. Последние 35 строк лога:$(RESET)"; \
		tail -n 35 "$$LOG_FILE"; \
		exit 1; \
	}
	@TEXINPUTS="$(abspath $(PDF_BUILD_DIR)):$(abspath $(PDF_SRC_DIR)):" pdflatex -synctex=1 \
		-output-directory=$(PDF_BUILD_DIR) \
		-interaction=batchmode \
		-include-directory=$(PDF_SRC_DIR) \
		-include-directory=$(PDF_BUILD_DIR) \
		-jobname=$$(basename $(OUTPUT_TEXSTUDIO_NAME) .tex) \
		$(PDF_SRC_DIR)/$(PDF_MAIN_FILE).tex || { \
		LOG_FILE="$(PDF_BUILD_DIR)/$$(basename $(OUTPUT_TEXSTUDIO_NAME) .tex).log"; \
		echo -e "$(RED)Ошибка компиляции. Последние 35 строк лога:$(RESET)"; \
		tail -n 35 "$$LOG_FILE"; \
		exit 1; \
	}
	@echo "Готово: $(PDF_TARGET)"

$(PDF_TARGET): $(LINT_MARKER) $(PDF_BUILD_TEX_FILES) $(BUILD_IMAGE_FILES) listings bibliography
	@echo "=== Сборка PDF отчёта ==="
	@cd $(PDF_BUILD_DIR) && pdflatex -interaction=batchmode -halt-on-error $(PDF_MAIN_FILE).tex || { \
		LOG_FILE="$(PDF_MAIN_FILE).log"; \
		{ echo -e "$(RED)Ошибка компиляции. Последние 35 строк лога:$(RESET)"; tail -n 35 "$$LOG_FILE"; } | less -R; \
		exit 1; \
	}
	@cd $(PDF_BUILD_DIR) && pdflatex -interaction=batchmode -halt-on-error $(PDF_MAIN_FILE).tex || { \
		LOG_FILE="$(PDF_MAIN_FILE).log"; \
		{ echo -e "$(RED)Ошибка компиляции. Последние 35 строк лога:$(RESET)"; tail -n 35 "$$LOG_FILE"; } | less -R; \
		exit 1; \
	}
	@echo "Готово: $(PDF_TARGET)"

listings-init:
	make -f scripts/listings/makefile SOURCE_DIR=../code init

listings:
	make -f scripts/listings/makefile SOURCE_DIR=../code 

# Phony front-end intentionally runs every time: additions/removals below research/papers
# are detected, while atomic content comparison preserves bibliography.tex mtime.
bibliography: bibliography-force

bibliography-force:
	@mkdir -p $(PDF_BUILD_DIR)
	@python3 $(BIB_SCRIPT_DIR)/merge.py $(BIB_ARGS)

research-index:
	@python3 $(PDF_SCRIPTS_DIR)/research.py --papers $(RESEARCH_PAPERS) index

research-check:
	@python3 $(PDF_SCRIPTS_DIR)/research.py --papers $(RESEARCH_PAPERS) check
	@python3 $(BIB_SCRIPT_DIR)/merge.py $(BIB_ARGS)

research-report:
	@python3 $(PDF_SCRIPTS_DIR)/research.py --papers $(RESEARCH_PAPERS) report

test:
	@python3 -m unittest discover -s tests -v

$(PDF_BUILD_DIR)/%.tex: $(PDF_SRC_DIR)/%.tex
	@mkdir -p $(dir $@)
	@cp $< $@
	@echo "Скопировано в build: $@"

$(LINT_MARKER): $(PDF_SRC_TEX_FILES) $(PDF_SCRIPTS_DIR)/lint_tex.py
	@python3 $(PDF_SCRIPTS_DIR)/lint_tex.py $(PDF_SRC_TEX_FILES)
	@mkdir -p $(PDF_BUILD_DIR)
	@touch $@

# === Генерация изображений из таблиц ===
$(PDF_IMAGES_SRC_DIR)/%.pdf: $(PDF_TABLES_SRC_DIR)/%.csv $(PDF_SCRIPTS_DIR)/generate_plot.py
	@echo -e "$(BLUE)Генерация изображения из таблицы: $< → $@$(RESET)"
	@mkdir -p $(dir $@)
	@python3 $(PDF_SCRIPTS_DIR)/generate_plot.py $< $@

$(PDF_TABLES_BUILD_DIR)/%.tex: $(PDF_TABLES_SRC_DIR)/%.csv $(PDF_SCRIPTS_DIR)/generate_table.py
	@echo "Генерация таблицы" $@
	@mkdir -p $(dir $@)
	@python3 $(PDF_SCRIPTS_DIR)/generate_table.py $< $@

generate-plantuml: $(PLANTUML_PDF_FILES)

generate-flowcharts: $(FLOWCHART_PDF_FILES)

# JSON is the editable source. GraphML and SVG are reproducible build artifacts.
$(FLOWCHART_BUILD_DIR)/%.svg: $(FLOWCHART_SOURCE_DIR)/%.json $(FLOWCHART_SCRIPT_DIR)/build_graphml.py $(FLOWCHART_SCRIPT_DIR)/render_preview.py | $(FLOWCHART_BUILD_DIR)
	@echo -e "$(GREEN)Генерация flowchart JSON → GraphML/SVG: $<$(RESET)"
	@python3 $(FLOWCHART_SCRIPT_DIR)/build_graphml.py --rebuild-layout $< $(FLOWCHART_BUILD_DIR)/$*.graphml
	@python3 $(FLOWCHART_SCRIPT_DIR)/render_preview.py $< $@ --layout grid --strict

$(PDF_IMAGES_SRC_DIR)/%.pdf: $(FLOWCHART_BUILD_DIR)/%.svg
	@echo -e "$(BLUE)Конвертация flowchart SVG → PDF (Inkscape): $<$(RESET)"
	@mkdir -p $(dir $@)
	@$(INKSCAPE) --export-type=pdf --export-area-drawing $< -o $@

$(FLOWCHART_BUILD_DIR):
	@mkdir -p $@

# Генерация SVG из PlantUML
$(PLANTUML_BUILD_DIR)/%.svg: $(PLANTUML_SOURCE_DIR)/%.plantuml | $(PLANTUML_BUILD_DIR)
	@echo -e "$(GREEN)Генерация PlantUML → SVG: $<$(RESET)"
	@$(PLANTUML) -tsvg -o $(abspath $(PLANTUML_BUILD_DIR)) $<

# Конвертация SVG в PDF через Inkscape
$(PDF_IMAGES_SRC_DIR)/%.pdf: $(PLANTUML_BUILD_DIR)/%.svg
	@echo -e "$(BLUE)Конвертация SVG → PDF (Inkscape): $<$(RESET)"
	@mkdir -p $(dir $@)
	@$(INKSCAPE) --export-type=pdf --export-area-drawing $< -o $@

$(PLANTUML_BUILD_DIR):
	@mkdir -p $@

# === Копирование ВСЕХ изображений в build ===
$(PDF_IMAGES_TARGET_DIR): $(PDF_REQUIRED_IMAGES)
	@mkdir -p $@

# Правило копирования для каждого файла (отслеживает изменения)
$(PDF_IMAGES_TARGET_DIR)/%.png: $(PDF_IMAGES_SRC_DIR)/%.png | $(PDF_IMAGES_TARGET_DIR)
	@cp $< $@
#	@echo -e "$(YELLOW)Скопировано: $< → $@$(RESET)"

$(PDF_IMAGES_TARGET_DIR)/%.pdf: $(PDF_IMAGES_SRC_DIR)/%.pdf | $(PDF_IMAGES_TARGET_DIR)
	@cp $< $@
#	@echo -e "$(YELLOW)Скопировано: $< → $@$(RESET)"

# Гарантируем, что все изображения скопированы перед сборкой PDF
$(BUILD_IMAGE_FILES): generate-plantuml generate-flowcharts $(PDF_GENERATED_TABLES)

open-pdf: pdf
	@echo -e "$(BLUE)Открытие PDF-файла...$(RESET)"
	@if [ -f "$(PDF_TARGET)" ]; then \
		if command -v xdg-open > /dev/null; then \
			xdg-open "$(PDF_TARGET)"; \
		elif command -v open > /dev/null; then \
			open "$(PDF_TARGET)"; \
		else \
			echo -e "$(RED)Не найдена команда для открытия PDF-файла$(RESET)"; \
			exit 1; \
		fi; \
	else \
		echo -e "$(RED)PDF-файл не найден: $(PDF_TARGET)$(RESET)"; \
	fi

clean:
	@echo "Очистка PDF build-директории и сгенерированных файлов..."
	@rm -rf $(PDF_BUILD_DIR)


%report.pdf: $(PDF_TARGET)
	@mkdir -p $(dir $@)
	cp -u $(PDF_TARGET) $@


copy-pdf-to-clipboard: $(PDF_TARGET)
	@FILE=$(PDF_TARGET); \
	if [ -z "$$FILE" ]; then \
		echo "❌ ОШИБКА: Укажите файл: make copy-pdf-to-clipboard FILE=build/report.pdf"; \
		exit 1; \
	fi; \
	if [ ! -f "$$FILE" ]; then \
		echo "❌ ОШИБКА: Файл '$$FILE' не существует"; \
		exit 1; \
	fi; \
	\
	ABS_PATH=$$(realpath "$$FILE"); \
	URI="file://$$ABS_PATH"; \
	\
	if [ "$$XDG_SESSION_TYPE" = "wayland" ] && command -v wl-copy >/dev/null; then \
		echo "$$URI" | wl-copy --type text/uri-list -n; \
		echo "✅ PDF '$$FILE' скопирован в буфер обмена"; \
		exit 0; \
	fi; \
	\
	if command -v xclip >/dev/null; then \
		echo "$$URI" | xclip -selection clipboard -t text/uri-list -i; \
		echo "✅ PDF '$$FILE' скопирован в буфер обмена"; \
		exit 0; \
	fi; \
	\
	echo "❌ ОШИБКА: Нет утилит для копирования файлов в буфер обмена"; \
	echo "   • Для Wayland: sudo pacman -S wl-clipboard"; \
	echo "   • Для X11: sudo pacman -S xclip"; \
	exit 1
