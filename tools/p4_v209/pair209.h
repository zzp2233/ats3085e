#pragma once
#define PAIR_ID 0x6177876cu
#define PROTO 209u
#define PAIR_TEXT "6177876c"
#define UID "4dc4e41cd588"
#define AID "42f2d5af0bd2"
#define LOCAL_COUNT 59
#define CASE_COUNT 65
#define CASE_ROWS {\
{1u,"probe",K_B,37u,67u,0u,2u,F_NONE,90u,0},\
{2u,"edge0",K_A,0u,0u,0u,2u,F_NONE,90u,0},\
{3u,"edge1",K_A,1u,1u,0u,2u,F_NONE,90u,0},\
{4u,"edge15",K_A,15u,15u,0u,2u,F_NONE,90u,0},\
{5u,"edge16",K_A,16u,16u,0u,2u,F_NONE,90u,0},\
{6u,"edge17",K_A,17u,17u,0u,2u,F_NONE,90u,0},\
{7u,"edge359",K_A,359u,359u,0u,2u,F_NONE,90u,0},\
{8u,"edge360",K_A,360u,360u,0u,2u,F_NONE,90u,0},\
{9u,"edge361",K_A,361u,361u,0u,2u,F_NONE,90u,0},\
{10u,"edge479",K_A,479u,479u,0u,2u,F_NONE,90u,0},\
{11u,"edge480",K_A,480u,480u,0u,2u,F_NONE,90u,0},\
{12u,"edge481",K_A,481u,481u,0u,2u,F_NONE,90u,0},\
{13u,"edge511",K_A,511u,511u,0u,2u,F_NONE,90u,0},\
{14u,"edge512",K_A,512u,512u,0u,2u,F_NONE,90u,0},\
{15u,"edge513",K_A,513u,513u,0u,2u,F_NONE,90u,0},\
{16u,"edge4095",K_A,4095u,4095u,0u,2u,F_NONE,90u,0},\
{17u,"edge4096",K_A,4096u,4096u,0u,2u,F_NONE,90u,0},\
{18u,"edge4097",K_A,4097u,4097u,0u,2u,F_NONE,90u,0},\
{19u,"edge4799",K_A,4799u,4799u,0u,2u,F_NONE,90u,0},\
{20u,"edge4800",K_A,4800u,4800u,0u,2u,F_NONE,90u,0},\
{21u,"edge4801",K_A,4801u,4801u,0u,2u,F_NONE,90u,0},\
{22u,"edge9599",K_A,9599u,9599u,0u,2u,F_NONE,90u,0},\
{23u,"edge9600",K_A,9600u,9600u,0u,2u,F_NONE,90u,0},\
{24u,"edge9601",K_A,9601u,9601u,0u,2u,F_NONE,90u,0},\
{25u,"edge16385",K_A,16385u,16385u,0u,2u,F_NONE,90u,0},\
{26u,"fragment",K_B,75978u,75978u,0u,2u,F_FRAG,15u,0},\
{27u,"sample1",K_B,96000u,0u,0u,1u,F_NONE,90u,0},\
{28u,"sample2",K_B,96000u,0u,0u,2u,F_NONE,90u,0},\
{29u,"spiUp",K_A,3393986u,0u,0u,2u,F_NONE,120u,0},\
{30u,"spiDown",K_A,0u,3393986u,0u,2u,F_NONE,120u,0},\
{31u,"direct",K_DIRECT,3393986u,0u,0u,2u,F_NONE,120u,0},\
{32u,"forward",K_B,3393986u,0u,0u,0u,F_NONE,120u,0},\
{33u,"duplex",K_B,3393986u,65536u,0u,0u,F_NONE,120u,0},\
{34u,"rate6",K_B,3393986u,0u,6u,0u,F_NONE,120u,0},\
{35u,"rate3",K_B,3393986u,0u,3u,0u,F_NONE,120u,0},\
{36u,"forward2",K_B,3393986u,0u,0u,0u,F_NONE,120u,0},\
{37u,"pause",K_B,384000u,256u,0u,1u,F_PAUSE,15u,0},\
{38u,"reverse",K_B,1024u,196608u,0u,1u,F_REVERSE,15u,0},\
{39u,"both",K_B,384000u,196608u,0u,1u,F_BOTH,15u,0},\
{40u,"cancel",K_B,384000u,196608u,0u,1u,F_CANCEL,15u,-21},\
{41u,"tls1",K_TLS,3418027u,0u,0u,0u,F_NONE,120u,0},\
{42u,"tls2",K_TLS,3418027u,0u,6u,0u,F_NONE,120u,0},\
{43u,"tls3",K_TLS,3418027u,0u,0u,0u,F_NONE,120u,0},\
{44u,"tlsSpi",K_FALL,3418027u,0u,0u,2u,F_NONE,120u,0},\
{45u,"short",K_B,14403u,877u,0u,1u,F_SHORT,15u,0},\
{46u,"again",K_B,14403u,877u,0u,1u,F_AGAIN,15u,0},\
{47u,"drop",K_A,14403u,877u,0u,1u,F_DROP,15u,0},\
{48u,"lostack",K_A,14403u,877u,0u,1u,F_LOSTACK,15u,0},\
{49u,"crc",K_A,14403u,877u,0u,1u,F_CRC,15u,0},\
{50u,"dup",K_A,14403u,877u,0u,1u,F_DUP,15u,0},\
{51u,"conflict",K_A,14403u,877u,0u,1u,F_CONFLICT,15u,0},\
{52u,"stale",K_A,14403u,877u,0u,1u,F_STALE,15u,0},\
{53u,"timeout",K_A,14403u,877u,0u,1u,F_TIMEOUT,15u,-22},\
{54u,"fin",K_B,14403u,877u,0u,1u,F_FIN,15u,-23},\
{55u,"rst",K_B,14403u,877u,0u,1u,F_RST,15u,-24},\
{56u,"reopen1",K_B,4097u,512u,0u,2u,F_NONE,90u,0},\
{57u,"reopen2",K_B,4098u,513u,0u,2u,F_NONE,90u,0},\
{58u,"reopen3",K_B,4099u,514u,0u,2u,F_NONE,90u,0},\
{59u,"recover",K_A,4801u,481u,0u,2u,F_NONE,90u,0},\
{60u,"wanProbe",K_C,4096u,512u,0u,2u,F_NONE,90u,0},\
{61u,"wanDirect",K_CDIRECT,3393986u,0u,0u,2u,F_NONE,120u,0},\
{62u,"wanForward",K_C,3393986u,0u,0u,2u,F_NONE,120u,0},\
{63u,"wan6",K_C,3393986u,0u,6u,2u,F_NONE,120u,0},\
{64u,"wanDown",K_C,32768u,65536u,0u,2u,F_NONE,90u,0},\
{65u,"wanPause",K_C,384000u,256u,0u,2u,F_PAUSE,15u,0}}
