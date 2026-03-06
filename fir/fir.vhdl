library IEEE;
use IEEE.STD_LOGIC_1164.ALL;
use IEEE.NUMERIC_STD.ALL;

entity fir is
    Generic (FILTER_TAPS  : integer := 19;
             INPUT_WIDTH  : integer := 16;
             COEFF_WIDTH  : integer := 16;
             OUTPUT_WIDTH : integer := 16 );
    Port (clk        : in  STD_LOGIC;
          valid      : in  STD_LOGIC;   -- advance delay line by one position
          coeff_we   : in  STD_LOGIC;
          coeff_addr : in  STD_LOGIC_VECTOR(4 downto 0);
          coeff_data : in  STD_LOGIC_VECTOR(COEFF_WIDTH-1 downto 0);
          data_i     : in  STD_LOGIC_VECTOR(INPUT_WIDTH-1 downto 0);
          data_o     : out STD_LOGIC_VECTOR(OUTPUT_WIDTH-1 downto 0) );
end fir;

architecture Behavioral of fir is

constant MAC_WIDTH : integer := COEFF_WIDTH + INPUT_WIDTH;

-- Delay line: x(0) = newest, x(FILTER_TAPS-1) = oldest.
-- Shifts by one position each time valid='1'.
type delay_line_t is array(0 to FILTER_TAPS-1) of signed(INPUT_WIDTH-1 downto 0);
signal x : delay_line_t := (others => (others => '0'));

-- Coefficient RAM initialised to the original low-pass values so the
-- filter works immediately without an explicit coefficient-load step.
type coeffs_t is array(0 to FILTER_TAPS-1) of signed(COEFF_WIDTH-1 downto 0);
signal b : coeffs_t := (x"07fb", x"08a5", x"0942", x"09ce", x"0a49", x"0ab0", x"0b02",
                        x"0b3d", x"0b61", x"0b6d", x"0b61", x"0b3d", x"0b02", x"0ab0",
                        x"0a49", x"09ce", x"0942", x"08a5", x"07fb");

-- Pipeline stage 2: products  x(i) * b(i)
type mults_t is array(0 to FILTER_TAPS-1) of signed(MAC_WIDTH-1 downto 0);
signal m : mults_t := (others => (others => '0'));

-- Pipeline stage 3: sum of all products
signal y_reg : signed(MAC_WIDTH-1 downto 0) := (others => '0');

begin

    -- Upper OUTPUT_WIDTH bits of 32-bit accumulator (same scaling as original)
    data_o <= std_logic_vector(y_reg(MAC_WIDTH-2+1 downto MAC_WIDTH-OUTPUT_WIDTH-1+1));

    process(clk)
        variable addr_int : integer;
        variable acc      : signed(MAC_WIDTH-1 downto 0);
    begin
        if rising_edge(clk) then

            -- Coefficient RAM write (takes effect next cycle)
            if coeff_we = '1' then
                addr_int := to_integer(unsigned(coeff_addr));
                if addr_int < FILTER_TAPS then
                    b(addr_int) <= signed(coeff_data);
                end if;
            end if;

            -- Stage 1: shift delay line on valid pulse only
            if valid = '1' then
                x(0) <= signed(data_i);
                for i in 1 to FILTER_TAPS-1 loop
                    x(i) <= x(i-1);
                end loop;
            end if;

            -- Stage 2: parallel multiply (all taps, every clock)
            for i in 0 to FILTER_TAPS-1 loop
                m(i) <= x(i) * b(i);
            end loop;

            -- Stage 3: parallel accumulate using variable (single clock, all taps)
            acc := (others => '0');
            for i in 0 to FILTER_TAPS-1 loop
                acc := acc + m(i);
            end loop;
            y_reg <= acc;

        end if;
    end process;

end Behavioral;
