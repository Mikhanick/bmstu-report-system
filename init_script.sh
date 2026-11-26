#!/bin/bash
set -e

# Тип отчёта. Запуск без флага сохраняет прежнее поведение и создаёт курсовую работу.
report_type="coursework"

show_usage() {
    cat <<'EOF'
Использование: ./init_script.sh [--type coursework|research|lab]

Типы отчёта:
  coursework  курсовая работа (по умолчанию)
  research    научно-исследовательская работа
  lab         простая лабораторная работа
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --type)
            if [ "$#" -lt 2 ]; then
                echo "Ошибка: после --type необходимо указать тип отчёта." >&2
                show_usage >&2
                exit 2
            fi
            report_type="$2"
            shift 2
            ;;
        --type=*)
            report_type=${1#--type=}
            shift
            ;;
        -h|--help)
            show_usage
            exit 0
            ;;
        *)
            echo "Ошибка: неизвестный аргумент '$1'." >&2
            show_usage >&2
            exit 2
            ;;
    esac
done

case "$report_type" in
    coursework|research|lab) ;;
    *)
        echo "Ошибка: неизвестный тип отчёта '$report_type'." >&2
        show_usage >&2
        exit 2
        ;;
esac

# Определение расположения скрипта
script_dir=$(dirname "$(realpath "$0")")
src_dir="$script_dir/report"
template_src_dir="$src_dir/templates/$report_type/src"

# Определение целевой директории
current_dir=$(pwd)
if [ "$(basename "$current_dir")" = "report" ]; then
    dest_dir="$current_dir"
    operation_mode="обновление текущей папки report"
else
    dest_dir="$current_dir/report"
    operation_mode="копирование в новую папку report"
fi

# Профиль применяется только при первой инициализации исходников. Повторный запуск
# не должен менять структуру и тексты уже существующего отчёта.
if [ -d "$dest_dir/src" ]; then
    existing_report=true
else
    existing_report=false
fi

# Цвета для вывода
GREEN='\033[1;32m'
YELLOW='\033[1;33m'
RED='\033[1;31m'
BLUE='\033[1;34m'
NC='\033[0m' # No Color

# Проверка существования исходной директории
if [ ! -d "$src_dir" ]; then
    echo -e "${RED}❌ Ошибка: Исходная папка не найдена: $src_dir${NC}" >&2
    echo -e "${YELLOW}ℹ️  Скрипт должен находиться в той же директории, что и папка report${NC}"
    exit 1
fi

# Проверка обязательных компонентов
for item in makefile scripts src AGENTS.md; do
    if [ ! -e "$src_dir/$item" ]; then
        echo -e "${RED}❌ Ошибка: Отсутствует обязательный элемент: $src_dir/$item${NC}" >&2
        exit 1
    fi
done
if [ ! -d "$template_src_dir" ]; then
    echo -e "${RED}❌ Ошибка: Не найден профиль отчёта: $template_src_dir${NC}" >&2
    exit 1
fi

echo -e "${BLUE}📋 Начало операции: $operation_mode${NC}"
echo -e "${BLUE}📦 Источник: ${src_dir}${NC}"
echo -e "${BLUE}📁 Назначение: ${dest_dir}${NC}"
echo -e "${BLUE}🧩 Профиль: ${report_type}${NC}"
echo -e "${BLUE}────────────────────────────────────────${NC}"

# Создание целевой директории (если нужно)
if [ ! -d "$dest_dir" ]; then
    mkdir -p "$dest_dir"
    echo -e "${YELLOW}🆕 Создана целевая директория: $dest_dir${NC}"
fi

# Копирование makefile с полной перезаписью
echo -e "${BLUE}📄 Копирование makefile с перезаписью...${NC}"
cp -vf "$src_dir/makefile" "$dest_dir/"

# Копирование scripts с полной перезаписью (рекурсивно)
echo -e "${BLUE}🔄 Копирование scripts с полной перезаписью...${NC}"
mkdir -p "$dest_dir/scripts"
while IFS= read -r -d '' source_file; do
    relative_path=${source_file#"$src_dir/scripts/"}
    target_file="$dest_dir/scripts/$relative_path"
    mkdir -p "$(dirname "$target_file")"
    cp -vf "$source_file" "$target_file"
done < <(find "$src_dir/scripts" -type f ! -path '*/__pycache__/*' ! -name '*.pyc' -print0)

# Общие файлы исходников не зависят от типа работы. Они добавляются только при
# отсутствии и не меняют пользовательский текст при повторной инициализации.
echo -e "${BLUE}🆕 Копирование общих файлов src без перезаписи...${NC}"
mkdir -p "$dest_dir/src"
for common_file in preambula.tex; do
    if [ -f "$src_dir/src/$common_file" ]; then
        cp --update=none -vf "$src_dir/src/$common_file" "$dest_dir/src/" 2>/dev/null || true
    fi
done
# links.tex нужен только старым отчётам, которые ещё используют \include{links}.
if [ "$existing_report" = true ] && [ -f "$src_dir/src/links.tex" ]; then
    cp --update=none -vf "$src_dir/src/links.tex" "$dest_dir/src/" 2>/dev/null || true
fi
for common_dir in bibliography images tables; do
    if [ -d "$src_dir/src/$common_dir" ]; then
        cp -r --update=none -vf "$src_dir/src/$common_dir" "$dest_dir/src/" 2>/dev/null || true
    fi
done

if [ "$existing_report" = false ]; then
    echo -e "${BLUE}🧩 Копирование структуры профиля ${report_type}...${NC}"
    cp -r -vf "$template_src_dir/"* "$dest_dir/src/"
else
    echo -e "${YELLOW}ℹ️  src уже существует: профиль не изменяет пользовательские .tex-файлы.${NC}"
fi

# AGENTS.md автоматически подгружается агентом из корня отчёта. Пользовательская
# версия имеет приоритет и при обновлении не перезаписывается.
cp --update=none -vf "$src_dir/AGENTS.md" "$dest_dir/AGENTS.md" 2>/dev/null || true

# Научные данные принадлежат пользователю: создаём структуру и копируем только
# отсутствующие шаблонные файлы. PDF, заметки и metadata никогда не затираются.
mkdir -p "$dest_dir/research/papers" "$dest_dir/.agents/skills/scientific-research" "$dest_dir/.agents/skills/generate-yed-flowchart"
if [ -d "$src_dir/research" ]; then
    cp -r --update=none -vf "$src_dir/research/"* "$dest_dir/research/" 2>/dev/null || true
fi
if [ -f "$script_dir/.agents/skills/scientific-research/SKILL.md" ]; then
    cp --update=none -vf "$script_dir/.agents/skills/scientific-research/SKILL.md" "$dest_dir/.agents/skills/scientific-research/" 2>/dev/null || true
fi
if [ -d "$script_dir/.agents/skills/generate-yed-flowchart" ]; then
    cp -r --update=none -vf "$script_dir/.agents/skills/generate-yed-flowchart/"* "$dest_dir/.agents/skills/generate-yed-flowchart/" 2>/dev/null || true
fi

echo -e "\n${GREEN}✅ Успешно завершено!${NC}"
echo -e "• makefile и scripts: ${YELLOW}перезаписаны${NC}"
echo -e "• src: ${GREEN}профиль ${report_type}, пользовательские файлы сохранены${NC}"
echo -e "• AGENTS.md: ${GREEN}добавлен без перезаписи${NC}"
echo -e "• Результат: ${dest_dir}"
